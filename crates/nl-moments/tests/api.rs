//! The contract's routes and statuses, over real HTTP on a free port.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use nl_moments::settings::Settings;
use nl_moments::{App, Judge, MAX_FLIGHTS, MAX_WAITING};
use nl_rules::play_moment::PlayMoment;
use nl_rules::provenance::default_physics_hash;
use tokio::net::TcpListener;
use tokio::task::JoinHandle;

const TOKEN: &str = "test-token-0123456789-0123456789-abcd";
/// Upside down with no height: the shipped Hybrid fails it with the AI flying.
const UPSIDE_DOWN: &str = "[1,0,0,0]";
const LEVEL: &str = "[0,0,0,1]";

/// A folder for one test, removed when the test ends.
struct Folder(PathBuf);

impl Folder {
    fn new(name: &str) -> Folder {
        let path = std::env::temp_dir().join(format!("nl-moments-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        Folder(path)
    }

    fn file(&self) -> PathBuf {
        self.0.join("moments.jsonl")
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

struct Server {
    app: Arc<App>,
    address: SocketAddr,
    stop: tokio::sync::oneshot::Sender<()>,
    task: JoinHandle<()>,
}

impl Server {
    async fn start(file: &Path, max_moments: usize) -> Server {
        let settings = Settings {
            port: 0,
            file: file.to_path_buf(),
            max_moments,
            token: TOKEN.to_string(),
        };
        let app = App::new(&settings).unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let (stop, stopped) = tokio::sync::oneshot::channel::<()>();
        let served = Arc::clone(&app);
        let task = tokio::spawn(async move {
            let until = async {
                let _ = stopped.await;
            };
            nl_moments::serve(served, listener, until).await.unwrap();
        });
        Server {
            app,
            address,
            stop,
            task,
        }
    }

    async fn stop(self) {
        self.stop.send(()).unwrap();
        self.task.await.unwrap();
    }

    async fn post(&self, body: &str) -> Reply {
        send(self.address, "POST", "/api/moments", "", body.as_bytes()).await
    }

    async fn download(&self, token: &str) -> Reply {
        let header = format!("Authorization: Bearer {token}\r\n");
        send(self.address, "GET", "/api/moments", &header, b"").await
    }
}

struct Reply {
    status: u16,
    /// Status line and headers, lower-cased.
    head: String,
    body: String,
}

async fn send(to: SocketAddr, method: &str, path: &str, headers: &str, body: &[u8]) -> Reply {
    let mut request = format!(
        "{method} {path} HTTP/1.1\r\nHost: test\r\nConnection: close\r\n{headers}\
         Content-Length: {}\r\n\r\n",
        body.len()
    )
    .into_bytes();
    request.extend_from_slice(body);
    let exchange = move || {
        let mut stream = TcpStream::connect(to).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(60)))
            .unwrap();
        stream.write_all(&request).unwrap();
        let mut reply = Vec::new();
        stream.read_to_end(&mut reply).unwrap();
        String::from_utf8(reply).unwrap()
    };
    let text = tokio::task::spawn_blocking(exchange).await.unwrap();
    let (head, body) = text.split_once("\r\n\r\n").unwrap();
    Reply {
        status: head.split(' ').nth(1).unwrap().parse().unwrap(),
        head: head.to_lowercase(),
        body: body.to_string(),
    }
}

/// A moment on flat ground, `x_m` along, so that each `x_m` is another moment.
fn moment(x_m: u32, rotation: &str) -> String {
    format!(
        r#"{{"v":1,"physics_hash":"{}","course":"flat","mode":"realistic","wind":{{"level":"off","yaw_rad":0.0}},"position_m":[{x_m},2,0],"rotation_xyzw":{rotation},"velocity_m_s":[0,0,0],"spin_rad_s":[0,0,0],"air_kg":200}}"#,
        default_physics_hash()
    )
}

/// The line the store writes for a moment.
fn canonical(text: &str) -> String {
    PlayMoment::from_json(text).unwrap().to_json() + "\n"
}

#[tokio::test]
async fn health_answers_ok() {
    let folder = Folder::new("health");
    let server = Server::start(&folder.file(), 10).await;

    let reply = send(server.address, "GET", "/api/health", "", b"").await;

    assert_eq!((reply.status, reply.body.as_str()), (200, "ok"));
    server.stop().await;
}

#[tokio::test]
async fn a_useful_moment_is_stored_once_and_downloaded_with_the_token() {
    let folder = Folder::new("stored");
    let server = Server::start(&folder.file(), 10).await;
    let sent = moment(0, UPSIDE_DOWN);

    let first = server.post(&sent).await;
    let again = server.post(&sent).await;
    let download = server.download(TOKEN).await;

    assert_eq!((first.status, again.status), (201, 200));
    assert_eq!(download.status, 200);
    assert_eq!(download.body, canonical(&sent));
    assert_eq!(
        std::fs::read_to_string(folder.file()).unwrap(),
        canonical(&sent)
    );
    server.stop().await;
}

#[tokio::test]
async fn refused_moments_say_why_and_are_not_stored() {
    let folder = Folder::new("refused");
    let server = Server::start(&folder.file(), 10).await;
    let bad_field = moment(0, UPSIDE_DOWN).replace("\"air_kg\":200", "\"air_kg\":999");

    for (body, named) in [
        (bad_field.as_str(), "`air_kg`"),
        ("not json", "play moment"),
        (moment(0, LEVEL).as_str(), "not useful"),
    ] {
        let reply = server.post(body).await;

        assert_eq!(reply.status, 422, "{body}");
        assert!(reply.body.contains(named), "{}", reply.body);
    }
    let not_text = send(server.address, "POST", "/api/moments", "", &[0xff, 0xfe]).await;
    assert_eq!(not_text.status, 422);
    assert_eq!(std::fs::read(folder.file()).unwrap(), b"");
    server.stop().await;
}

#[tokio::test]
async fn a_body_over_the_limit_is_refused() {
    let folder = Folder::new("large");
    let server = Server::start(&folder.file(), 10).await;

    let reply = server.post(&"x".repeat(1025)).await;

    assert_eq!(reply.status, 413);
    server.stop().await;
}

#[tokio::test]
async fn the_download_needs_the_right_token() {
    let folder = Folder::new("token");
    let server = Server::start(&folder.file(), 10).await;
    let wrong = TOKEN.replace("abcd", "abce");

    for token in [wrong.as_str(), &TOKEN[..TOKEN.len() - 1], ""] {
        let reply = server.download(token).await;

        assert_eq!(reply.status, 401, "{token}");
        assert!(reply.head.contains("www-authenticate: bearer"));
    }
    let no_header = send(server.address, "GET", "/api/moments", "", b"").await;
    assert_eq!(no_header.status, 401);
    server.stop().await;
}

#[tokio::test]
async fn a_full_store_takes_no_more_but_still_knows_its_own() {
    let folder = Folder::new("full");
    let server = Server::start(&folder.file(), 1).await;

    let first = server.post(&moment(0, UPSIDE_DOWN)).await;
    let second = server.post(&moment(1, UPSIDE_DOWN)).await;
    let again = server.post(&moment(0, UPSIDE_DOWN)).await;

    assert_eq!((first.status, second.status, again.status), (201, 507, 200));
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread")]
async fn the_same_moment_sent_at_once_is_stored_once() {
    let folder = Folder::new("concurrent");
    let server = Server::start(&folder.file(), 100).await;
    let sent = moment(0, UPSIDE_DOWN);
    let request = || server.post(&sent);

    let replies = tokio::join!(
        request(),
        request(),
        request(),
        request(),
        request(),
        request()
    );

    let replies = [
        replies.0, replies.1, replies.2, replies.3, replies.4, replies.5,
    ];
    let mut statuses: Vec<u16> = replies.iter().map(|reply| reply.status).collect();
    statuses.sort_unstable();
    assert_eq!(statuses, [200, 200, 200, 200, 200, 201]);
    assert_eq!(
        std::fs::read_to_string(folder.file()).unwrap(),
        canonical(&sent)
    );
    server.stop().await;
}

#[tokio::test]
async fn a_full_queue_answers_429_with_retry_after() {
    let folder = Folder::new("queue");
    let server = Server::start(&folder.file(), 10).await;
    let places: Vec<_> = (0..MAX_FLIGHTS + MAX_WAITING)
        .map(|_| server.app.gate().try_enter().unwrap())
        .collect();

    let turned_away = server.post(&moment(0, UPSIDE_DOWN)).await;
    drop(places);
    let later = server.post(&moment(0, UPSIDE_DOWN)).await;

    assert_eq!(turned_away.status, 429);
    assert!(turned_away.head.contains("retry-after: 5"));
    assert_eq!(later.status, 201);
    server.stop().await;
}

#[tokio::test(flavor = "multi_thread")]
async fn a_waiting_moment_is_flown_when_a_flight_ends() {
    let folder = Folder::new("waiting");
    let server = Server::start(&folder.file(), 10).await;
    let mut flights = Vec::new();
    for _ in 0..MAX_FLIGHTS {
        flights.push(server.app.gate().flight().await.unwrap());
    }
    let sent = moment(0, UPSIDE_DOWN);
    {
        let mut reply = std::pin::pin!(server.post(&sent));

        let early = tokio::time::timeout(Duration::from_millis(300), &mut reply).await;
        drop(flights);

        assert!(early.is_err(), "flown while every flight was taken");
        assert_eq!(reply.await.status, 201);
    }
    server.stop().await;
}

#[tokio::test]
async fn a_restart_keeps_the_moments() {
    let folder = Folder::new("restart");
    let first = Server::start(&folder.file(), 10).await;
    first.post(&moment(0, UPSIDE_DOWN)).await;
    first.stop().await;

    let second = Server::start(&folder.file(), 10).await;
    let again = second.post(&moment(0, UPSIDE_DOWN)).await;

    assert_eq!(second.app.loaded().current, 1);
    assert_eq!(again.status, 200);
    second.stop().await;
}

#[tokio::test]
async fn a_torn_last_line_is_cut_off_and_older_physics_is_kept_but_skipped() {
    let folder = Folder::new("torn");
    let kept = canonical(&moment(0, UPSIDE_DOWN));
    let old =
        canonical(&moment(1, UPSIDE_DOWN)).replace(&default_physics_hash(), "0000000000000000");
    let torn = &kept[..40];
    std::fs::write(folder.file(), format!("{old}{kept}{torn}")).unwrap();

    let server = Server::start(&folder.file(), 3).await;
    let added = server.post(&moment(2, UPSIDE_DOWN)).await;
    // The older line still takes a place in the file.
    let over = server.post(&moment(3, UPSIDE_DOWN)).await;

    let found = server.app.loaded();
    assert_eq!((found.current, found.old_physics), (1, 1));
    assert_eq!((found.unreadable, found.torn_bytes), (0, 40));
    assert_eq!((added.status, over.status), (201, 507));
    assert_eq!(
        server.download(TOKEN).await.body,
        format!("{old}{kept}{}", canonical(&moment(2, UPSIDE_DOWN)))
    );
    server.stop().await;
}

/// The hardest valid moments: the limits of play.toml, the edges of the course, below the
/// ground, a storm with an absurd heading, both modes. Each flight ends by the episode's
/// time limit and none panics.
#[test]
fn hostile_but_valid_moments_end_within_the_time_limit() {
    let judge = Judge::built_in().unwrap();
    let positions = [
        "[-2000,-20,-2000]",
        "[2000,300,2000]",
        "[0,-20,0]",
        "[0,0,0]",
    ];
    let rotations = [UPSIDE_DOWN, "[0.7071068,0,0,0.7071068]"];
    for position in positions {
        for rotation in rotations {
            for (mode, air_kg) in [("realistic", "0"), ("arcade", "260")] {
                let text = format!(
                    r#"{{"v":1,"physics_hash":"{}","course":"flat","mode":"{mode}","wind":{{"level":"storm","yaw_rad":3e38}},"position_m":{position},"rotation_xyzw":{rotation},"velocity_m_s":[69,-69,69],"spin_rad_s":[23,-23,23],"air_kg":{air_kg}}}"#,
                    default_physics_hash()
                );
                let moment = PlayMoment::from_json(&text).unwrap();
                let started = std::time::Instant::now();

                judge.fly(&moment).unwrap();

                // Generous for a debug build on a busy machine; a flight is 8 s of sim.
                assert!(started.elapsed() < Duration::from_secs(30), "{text}");
            }
        }
    }
}

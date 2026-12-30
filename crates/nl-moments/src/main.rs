//! Starts the sharing server: settings from the environment, stopped by SIGTERM (what
//! Railway and Docker send) or Ctrl-C.

use std::net::Ipv6Addr;
use std::process::ExitCode;

use nl_moments::App;
use nl_moments::settings::Settings;
use tokio::net::TcpListener;
use tokio::signal::unix::{SignalKind, signal};

#[tokio::main]
async fn main() -> ExitCode {
    match run().await {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("moments: {error}");
            ExitCode::FAILURE
        }
    }
}

async fn run() -> Result<(), Box<dyn std::error::Error>> {
    let settings = Settings::read(|name| std::env::var(name).ok())?;
    // Listening for the signals first: one sent during start-up then stops us cleanly.
    let mut terminate = signal(SignalKind::terminate())?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    let app = App::new(&settings)?;
    let found = app.loaded();
    if found.torn_bytes > 0 {
        println!(
            "moments: cut off a half-written last line ({} bytes)",
            found.torn_bytes
        );
    }
    println!(
        "moments: {} stored; skipped {} from older physics and {} unreadable",
        found.current, found.old_physics, found.unreadable
    );
    // [::] takes IPv4 too on Linux; Railway's private network may be IPv6 only.
    let listener = TcpListener::bind((Ipv6Addr::UNSPECIFIED, settings.port)).await?;
    println!("moments: listening on port {}", settings.port);
    let stop = async move {
        tokio::select! {
            _ = terminate.recv() => {}
            _ = interrupt.recv() => {}
        }
    };
    nl_moments::serve(app, listener, stop).await?;
    println!("moments: stopped");
    Ok(())
}

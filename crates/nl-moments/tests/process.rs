//! The program itself: it refuses to start without a token and stops cleanly on SIGTERM.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

use std::io::{BufRead, BufReader};
use std::process::{Command, Stdio};

fn server() -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_nl-moments"));
    command.env_clear();
    command
}

#[test]
fn it_refuses_to_start_without_a_long_enough_token_and_never_prints_it() {
    for token in [None, Some("short-secret")] {
        let mut command = server();
        command.env("MOMENTS_FILE", "unused.jsonl");
        if let Some(token) = token {
            command.env("MOMENTS_TOKEN", token);
        }

        let output = command.output().unwrap();

        let printed = String::from_utf8(output.stderr).unwrap();
        assert!(!output.status.success());
        assert!(printed.contains("MOMENTS_TOKEN"), "{printed}");
        assert!(!printed.contains("short-secret"), "{printed}");
    }
}

#[test]
fn sigterm_stops_it_cleanly() {
    let file = std::env::temp_dir().join(format!("nl-moments-sigterm-{}", std::process::id()));
    let mut child = server()
        .env("MOMENTS_TOKEN", "test-token-0123456789-0123456789-abcd")
        .env("MOMENTS_FILE", &file)
        .env("PORT", "0")
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    let mut lines = BufReader::new(child.stdout.take().unwrap()).lines();
    let listening = lines.any(|line| line.unwrap().contains("listening"));

    let killed = Command::new("kill")
        .args(["-TERM", &child.id().to_string()])
        .status()
        .unwrap();
    let ended = child.wait().unwrap();
    let _ = std::fs::remove_file(&file);

    assert!(listening && killed.success());
    assert!(ended.success(), "{ended}");
}

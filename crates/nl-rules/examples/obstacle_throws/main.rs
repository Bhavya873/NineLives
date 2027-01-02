//! Writes the obstacle generator's shapes for the hard hits (docs/research/hard-hits.md):
//!
//!     cargo run --release -p nl-rules --example obstacle_throws -- build/obstacle_throws.toml

mod throws;

use std::process::ExitCode;

fn run(path: &str) -> Result<(), String> {
    let export = throws::export()?;
    std::fs::write(path, throws::to_toml(&export))
        .map_err(|error| format!("cannot write {path}: {error}"))?;
    println!(
        "{} variations, {} shapes thrown at: {path}",
        export.variations.len(),
        export.throws.len()
    );
    Ok(())
}

fn main() -> ExitCode {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let [path] = arguments.as_slice() else {
        eprintln!("usage: obstacle_throws <out file>");
        return ExitCode::from(2);
    };
    match run(path) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("obstacle_throws: {error}");
            ExitCode::FAILURE
        }
    }
}

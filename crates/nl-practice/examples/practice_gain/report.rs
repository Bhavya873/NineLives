//! The results file: every run, and the mean gain for each method and number of crashes.

use std::error::Error;
use std::process::Command;

use nl_rules::provenance::{default_physics_hash, text_hash};
use serde_json::{Map, Value, json};

use crate::{Args, Judge, ORDINARY_STARTS, Run, SHIPPED};

/// Fields that must match for an earlier file's runs to be kept.
const SAME_MEASUREMENT: [&str; 5] = [
    "git_sha",
    "policy_hash",
    "physics_hash",
    "dev_seeds",
    "episodes_budget",
];

/// Writes the runs, with those of other players already in the file, and prints the
/// summary.
pub fn write(args: &Args, judge: &Judge, runs: &[Run], wall_s: f32) -> Result<(), Box<dyn Error>> {
    let useful = judge
        .unseen
        .iter()
        .filter(|exam| !exam.shipped && exam.ai_had_nozzles)
        .count();
    let mut report = json!({
        "command": "cargo run --release -p nl-practice --example practice_gain",
        "git_sha": git_sha(),
        "physics_hash": default_physics_hash(),
        "policy_hash": text_hash(&[SHIPPED]),
        "dev_seeds": args.dev,
        "episodes_budget": args.episodes,
        "threads": args.threads,
        "unseen_moments": judge.unseen.len(),
        "unseen_useful": useful,
        "ordinary_starts_per_stage": ORDINARY_STARTS,
    });
    let mut all_runs = earlier_runs(args, &report);
    let mut total_wall_s = f64::from(wall_s);
    total_wall_s += all_runs
        .iter()
        .filter_map(|run| run["wall_s"].as_f64())
        .sum::<f64>()
        / args.threads.max(1) as f64;
    for run in runs {
        all_runs.push(serde_json::to_value(run)?);
    }
    all_runs.sort_by_key(sort_key);
    let summary = summary(&all_runs);
    for line in &summary {
        println!("{line}");
    }
    report["approximate_wall_s"] = json!(total_wall_s.round());
    report["summary"] = Value::Array(summary);
    report["runs"] = Value::Array(all_runs);
    std::fs::write(&args.out, serde_json::to_string_pretty(&report)? + "\n")?;
    println!(
        "{useful} of {} unseen crashes are useful",
        judge.unseen.len()
    );
    println!("wrote {} in {wall_s:.0} s", args.out);
    Ok(())
}

/// The runs in the output file of players this invocation did not run, if the file holds
/// the same measurement.
fn earlier_runs(args: &Args, report: &Value) -> Vec<Value> {
    let Ok(text) = std::fs::read_to_string(&args.out) else {
        return Vec::new();
    };
    let Ok(earlier) = serde_json::from_str::<Value>(&text) else {
        return Vec::new();
    };
    if SAME_MEASUREMENT
        .iter()
        .any(|&key| earlier[key] != report[key])
    {
        return Vec::new();
    }
    let ran = args.first_player..args.first_player + args.players;
    let runs = earlier["runs"].as_array().cloned().unwrap_or_default();
    runs.into_iter()
        .filter(|run| !run["player"].as_u64().is_some_and(|p| ran.contains(&p)))
        .collect()
}

/// Method, then crashes, then player.
fn sort_key(run: &Value) -> (String, u64, u64) {
    (
        run["method"].as_str().unwrap_or_default().to_string(),
        run["crashes"].as_u64().unwrap_or_default(),
        run["player"].as_u64().unwrap_or_default(),
    )
}

/// One line per method and number of crashes, over the players. `runs` must be sorted.
fn summary(runs: &[Value]) -> Vec<Value> {
    let mut lines = Vec::new();
    let same_group = |a: &Value, b: &Value| {
        let (a, b) = (sort_key(a), sort_key(b));
        (a.0, a.1) == (b.0, b.1)
    };
    for group in runs.chunk_by(same_group) {
        let mut line = Map::new();
        line.insert("method".into(), group[0]["method"].clone());
        line.insert("crashes".into(), group[0]["crashes"].clone());
        line.insert("players".into(), json!(group.len()));
        for score in ["unseen", "ordinary_a", "ordinary_f"] {
            let gains: Vec<i64> = group.iter().map(|run| gain(&run[score])).collect();
            let mean = gains.iter().sum::<i64>() as f64 / gains.len() as f64;
            line.insert(format!("{score}_mean_gain"), json!(mean));
            line.insert(format!("{score}_worst_gain"), json!(gains.iter().min()));
            line.insert(format!("{score}_best_gain"), json!(gains.iter().max()));
        }
        let held = |run: &Value, key: &str| run["progress"][key].as_i64().unwrap_or(0);
        let held_gain: i64 = group
            .iter()
            .map(|run| held(run, "held_out_saves_now") - held(run, "held_out_saves_before"))
            .sum();
        let accepted: i64 = group.iter().map(|run| held(run, "accepted")).sum();
        line.insert(
            "held_out_mean_gain".into(),
            json!(held_gain as f64 / group.len() as f64),
        );
        line.insert("versions_accepted".into(), json!(accepted));
        lines.push(Value::Object(line));
    }
    lines
}

/// Saves gained, in cases.
fn gain(score: &Value) -> i64 {
    score["after"].as_i64().unwrap_or(0) - score["before"].as_i64().unwrap_or(0)
}

/// The commit, with "-dirty" if code or configs differ from it.
fn git_sha() -> String {
    let git = |args: &[&str]| {
        Command::new("git")
            .args(args)
            .current_dir(env!("CARGO_MANIFEST_DIR"))
            .output()
            .ok()
            .map(|output| String::from_utf8_lossy(&output.stdout).trim().to_string())
    };
    let Some(sha) = git(&["rev-parse", "HEAD"]).filter(|sha| !sha.is_empty()) else {
        return "unknown".to_string();
    };
    match git(&[
        "status",
        "--porcelain",
        "--",
        "../../configs",
        "../../crates",
    ]) {
        Some(changed) if !changed.is_empty() => format!("{sha}-dirty"),
        _ => sha,
    }
}

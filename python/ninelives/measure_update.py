"""Compares the PPO update's time across torch thread counts.

    python -m ninelives.measure_update --cars 4096 --threads 1 2 4 8

Torch's own default thread count is measured first as "before", then each count in
`--threads`. Each measurement is `measure_speed`'s: real PPO training in a fresh process
after a warm-up round. The result goes to results/update_speed.json with the count that
passed `chosen_threads`, or null.
"""

import argparse
import json
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import torch

from ninelives.measure_speed import (
    WARMUP_UPDATES,
    at_least,
    machine_details,
    measure_once,
    recorded_path,
    run_in_fresh_process,
    settings,
)
from ninelives.provenance import git_sha
from ninelives.sim_config import REPO_ROOT
from ninelives.train_config import load_train_config

NOTE = (
    "update_seconds is the PPO update time of the timed rounds, from each rollout's end to "
    "the next rollout or the end of training. steps_per_second covers whole rounds, rollout "
    "and update. Both leave out the warm-up round. A spread is max - min over the repeats. "
    "A thread count passes if its median update beats the default's by more than the larger "
    "spread and its median steps per second is not lower; chosen_torch_threads is the "
    "passing count with the fastest update, or null."
)


def summarize(torch_threads: int, repeats: list[dict[str, Any]]) -> dict[str, Any]:
    """One thread count's result: its repeats, their median update time and speed, and the
    update time's spread in seconds."""
    updates = [repeat["update_seconds"] for repeat in repeats]
    return {
        "torch_threads": torch_threads,
        "update_seconds": statistics.median(updates),
        "update_spread_seconds": max(updates) - min(updates),
        "steps_per_second": statistics.median(repeat["steps_per_second"] for repeat in repeats),
        "repeats": repeats,
    }


def chosen_threads(default: dict[str, Any], candidates: list[dict[str, Any]]) -> int | None:
    """The thread count worth keeping instead of the default, or None."""
    passing = [
        row
        for row in candidates
        if default["update_seconds"] - row["update_seconds"]
        > max(default["update_spread_seconds"], row["update_spread_seconds"])
        and row["steps_per_second"] >= default["steps_per_second"]
    ]
    if not passing:
        return None
    return min(passing, key=lambda row: row["update_seconds"])["torch_threads"]


def table(results: list[dict[str, Any]]) -> str:
    """The results as a short text table."""
    lines = [f"{'threads':>8} {'update s':>9} {'spread s':>9} {'steps/s':>9}"]
    for row in results:
        lines.append(
            f"{row['torch_threads']:>8} {row['update_seconds']:>9.2f} "
            f"{row['update_spread_seconds']:>9.2f} {row['steps_per_second']:>9.0f}"
        )
    return "\n".join(lines)


def parse_args(argv: list[str] | None, default_threads: int) -> argparse.Namespace:
    """The command line (`argv`, or the real one when None)."""
    parser = argparse.ArgumentParser(description="Compare the update's torch thread counts.")
    parser.add_argument("--cars", type=at_least(1), required=True, help="number of cars")
    parser.add_argument(
        "--threads",
        type=at_least(1),
        nargs="+",
        required=True,
        help=f"thread counts to compare with torch's default, here {default_threads}",
    )
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "configs/train/base.yaml")
    parser.add_argument("--repeats", type=at_least(3), default=3, help="runs per thread count")
    parser.add_argument(
        "--min-steps", type=at_least(1), default=1_000_000, help="steps timed per run, at least"
    )
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results/update_speed.json")
    args = parser.parse_args(argv)
    if len(set(args.threads)) != len(args.threads):
        parser.error("--threads lists a number twice")
    if default_threads in args.threads:
        parser.error(f"--threads: {default_threads} is the default, which is always measured")
    return args


def main(argv: list[str] | None = None) -> int:
    """Measures every thread count, writes the results file and returns the exit code."""
    default_threads = torch.get_num_threads()
    args = parse_args(argv, default_threads)
    config = load_train_config(args.config)
    report: dict[str, Any] = {
        "note": NOTE,
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_sha": git_sha(),
        "config": recorded_path(args.config),
        "cars": args.cars,
        "seed": config.seed,
        "ppo": settings(config),
        "warmup_updates": WARMUP_UPDATES,
        "min_steps": args.min_steps,
        "default_torch_threads": default_threads,
        "machine": machine_details(),
    }
    counts = [default_threads, *args.threads]
    repeats: dict[int, list[dict[str, Any]]] = {count: [] for count in counts}
    # Repeats outside, thread counts inside: slow drift of the machine hits every count.
    for repeat in range(args.repeats):
        for count in counts:
            run = run_in_fresh_process(measure_once, args.config, args.cars, args.min_steps, count)
            repeats[count].append(run)
            print(
                f"repeat {repeat + 1}/{args.repeats}, {count} threads: update "
                f"{run['update_seconds']:.2f} s, {run['steps_per_second']:.0f} steps/s",
                flush=True,
            )
    results = [summarize(count, repeats[count]) for count in counts]
    report["chosen_torch_threads"] = chosen_threads(results[0], results[1:])
    report["results"] = results
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(table(results))
    print(f"chosen torch threads: {report['chosen_torch_threads']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

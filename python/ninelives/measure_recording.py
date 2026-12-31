"""Measures what recording costs a MuJoCo eval, and how large a run's file is.

    python -m ninelives.measure_recording

Flies the PD eval on stage A with recording off and with `--record all`, taking turns,
each in a fresh process, and times it up to the last file being complete. The result, with
machine details, goes to results/recording_speed.json. Exits 1 if recording makes the
eval more than `TARGET_SLOWDOWN` slower.
"""

import argparse
import json
import logging
import platform
import resource
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from ninelives.eval import evaluate, positive_int
from ninelives.measure_speed import machine_details, peak_memory_bytes, run_in_fresh_process
from ninelives.mujoco_batch import load_mujoco_module
from ninelives.provenance import git_sha
from ninelives.recording import RecordRequest
from ninelives.sim_config import REPO_ROOT

log = logging.getLogger(__name__)

TARGET_SLOWDOWN = 0.05


def measure_once(
    episodes: int,
    record: bool,
    stage: str = "A",
    first_seed: int = 0,
    randomize: bool = False,
) -> dict[str, Any]:
    """One eval's seconds, physics steps per second, peak memory and, when recording, the
    files' mean size and how often the simulator waited. Call it in a fresh process."""
    with tempfile.TemporaryDirectory() as folder:
        request = RecordRequest("all", Path(folder)) if record else None
        start = time.perf_counter()
        report = evaluate(
            "pd",
            stage,
            "realistic",
            episodes,
            first_seed,
            randomize=randomize,
            simulator="mujoco",
            record=request,
        )
        seconds = time.perf_counter() - start
        step_s = load_mujoco_module().PHYSICS_DT_S
        steps = sum(round(row["duration_s"] / step_s) for row in report["episodes"])
        result = {
            "seconds": seconds,
            "steps_per_second": steps / seconds,
            "peak_memory_bytes": peak_memory_bytes(
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, platform.system()
            ),
        }
        if request is not None:
            sizes = [path.stat().st_size for path in Path(folder).glob("*.mcap")]
            result["bytes_per_run"] = statistics.mean(sizes)
            result["bytes_per_step"] = sum(sizes) / steps
            result["waits"] = request.waits
        return result


def summarize(off: list[dict[str, Any]], on: list[dict[str, Any]]) -> dict[str, Any]:
    """The medians of both, the slowdown (recorded time over plain time, less 1) and
    whether it is within the target."""
    plain = statistics.median(run["seconds"] for run in off)
    recorded = statistics.median(run["seconds"] for run in on)
    slowdown = recorded / plain - 1
    return {
        "seconds_without": plain,
        "seconds_with": recorded,
        "slowdown": slowdown,
        "target_slowdown": TARGET_SLOWDOWN,
        "meets_target": slowdown <= TARGET_SLOWDOWN,
        "bytes_per_run": on[0]["bytes_per_run"],
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Measure the cost of recording an eval.")
    parser.add_argument("--episodes", type=positive_int, default=1000)
    parser.add_argument("--repeats", type=positive_int, default=5)
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results/recording_speed.json")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    runs: dict[bool, list[dict[str, Any]]] = {False: [], True: []}
    for repeat in range(args.repeats):
        for record in (False, True):
            run = run_in_fresh_process(measure_once, args.episodes, record)
            log.info(f"repeat {repeat + 1}, record={record}: {run['seconds']:.2f} s")
            runs[record].append(run)
    summary = summarize(runs[False], runs[True])
    report = {
        "what": f"PD eval, stage A, realistic, {args.episodes} episodes on MuJoCo",
        "git_sha": git_sha(),
        "machine": machine_details(),
        **summary,
        "without": runs[False],
        "with": runs[True],
    }
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    log.info(
        f"recording: {summary['slowdown']:+.1%} time, "
        f"{summary['bytes_per_run'] / 1000:.0f} kB per run; wrote {args.out}"
    )
    if not summary["meets_target"]:
        raise SystemExit(f"missed: recording is more than {TARGET_SLOWDOWN:.0%} slower")


if __name__ == "__main__":
    main()

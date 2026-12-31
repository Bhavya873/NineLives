"""Measures what recording costs a MuJoCo eval, and how large a run's file is.

    python -m ninelives.measure_recording --before <PYTHONPATH of an earlier checkout's build>

Flies the PD eval with recording off and with `--record all`, taking turns, each in a
fresh process, and times it up to the last file being complete: Stage A on the `--before`
build and on this one, and Stage F with randomized cars on this one. The result, with each
case's commit and machine details, goes to results/recording_speed.json. Exits 1 if
recording makes an eval of this build more than `TARGET_SLOWDOWN` slower.
"""

import argparse
import json
import logging
import os
import platform
import resource
import statistics
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ninelives.eval import evaluate, positive_int
from ninelives.measure_course_speed import on_earlier_build
from ninelives.measure_speed import machine_details, peak_memory_bytes, run_in_fresh_process
from ninelives.mujoco_batch import load_mujoco_module
from ninelives.provenance import git_sha
from ninelives.recording import RecordRequest
from ninelives.sim_config import REPO_ROOT

log = logging.getLogger(__name__)

TARGET_SLOWDOWN = 0.05
# The seeds set aside for these measurements.
FIRST_SEED = 28_620_000


@dataclass(frozen=True)
class Case:
    """An eval to time. `earlier` runs it on the `--before` build."""

    stage: str
    randomize: bool = False
    earlier: bool = False


CASES = {
    "stage_a_before": Case("A", earlier=True),
    "stage_a_after": Case("A"),
    "stage_f_random_cars_after": Case("F", randomize=True),
}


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


def time_once(case: Case, build: str | None, episodes: int, record: bool) -> dict[str, Any]:
    """`measure_once` of `case` on the earlier build at `build`, or on this one if None,
    with the load it ran under."""
    args = (episodes, record, case.stage, FIRST_SEED, case.randomize)
    if build is None:
        run = run_in_fresh_process(measure_once, *args)
    else:
        run = on_earlier_build(build, "ninelives.measure_recording.measure_once", *args)
    return {**run, "load_average": list(os.getloadavg())}


def commit_of(build: str | None) -> str:
    """The commit of the earlier build at `build`, or of this one if None."""
    if build is None:
        return git_sha()
    return on_earlier_build(build, "ninelives.provenance.git_sha")


def measure(before: str | None, episodes: int, repeats: int) -> dict[str, Any]:
    """The report. Without `before`, only this build is measured."""
    machine = machine_details()
    cases = {name: case for name, case in CASES.items() if before or not case.earlier}
    builds = {name: before if case.earlier else None for name, case in cases.items()}
    runs: dict[tuple[str, bool], list[dict[str, Any]]] = {}
    for repeat in range(repeats):
        for name, case in cases.items():
            for record in (False, True):
                run = time_once(case, builds[name], episodes, record)
                log.info(f"repeat {repeat + 1}, {name}, record={record}: {run['seconds']:.2f} s")
                runs.setdefault((name, record), []).append(run)
    return {
        "what": f"PD eval, realistic, {episodes} episodes on MuJoCo",
        "first_seed": FIRST_SEED,
        "machine": machine,
        "cases": {
            name: {
                "stage": case.stage,
                "randomized": case.randomize,
                "git_sha": commit_of(builds[name]),
                **summarize(runs[name, False], runs[name, True]),
                "without": runs[name, False],
                "with": runs[name, True],
            }
            for name, case in cases.items()
        },
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Measure the cost of recording an eval.")
    parser.add_argument("--before", help="PYTHONPATH that imports the earlier build")
    parser.add_argument("--episodes", type=positive_int, default=1000)
    parser.add_argument("--repeats", type=positive_int, default=5)
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results/recording_speed.json")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    report = measure(args.before, args.episodes, args.repeats)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    missed = []
    for name, case in report["cases"].items():
        log.info(
            f"{name}: recording {case['slowdown']:+.1%} time, "
            f"{case['bytes_per_run'] / 1000:.0f} kB per run"
        )
        if not CASES[name].earlier and not case["meets_target"]:
            missed.append(name)
    log.info(f"wrote {args.out}")
    if missed:
        raise SystemExit(
            f"missed: recording is more than {TARGET_SLOWDOWN:.0%} slower in {', '.join(missed)}"
        )


if __name__ == "__main__":
    main()

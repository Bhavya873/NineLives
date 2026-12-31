"""What courses, Stage D and Stage F cost MuJoCo training: its speed, and the time to reset
a car.

    PYTHONPATH=build/cpp/python python -m ninelives.measure_course_speed \\
        --before <PYTHONPATH of an earlier checkout's build>

Speed is `cpp_with_rules` of `ninelives.measure_mujoco_batch` (car control steps per
second, random actions, resets included): Stage A on the `--before` build and on this one,
and Stages D and F on this one, each repeat in a fresh process, all interleaved.

Reset cost is per car, for every car of a batch reset at once: on flat ground, on Stage F,
on Stage F flown on a course with a ramp and a box (which compiles a model for each car),
and on Stage D, whose generated courses do too. The `--before` build has no Stage D, so it
times the other three. `place` is the C++ part; `reset` adds the Rust rules starting the
episode.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ninelives.env import performance_cores
from ninelives.measure_mujoco_batch import measure_once, mujoco_version
from ninelives.measure_speed import machine_details, run_in_fresh_process, summarize
from ninelives.sim_config import REPO_ROOT, load_sim_config

CARS = (64, 512)
RESET_CARS = 64
# Resets of the whole batch timed for each case, after one that is not.
RESETS = 20
RAMP_AND_BOX = {
    "version": 1,
    "name": "ramp and box",
    "start": {"pos": [0, 0.7, 0]},
    "bounds": {"min": [-20, -20, -40], "max": [300, 60, 40]},
    "pieces": [
        {"type": "ramp", "pos": [20, 0, 0], "length": 12, "width": 10, "angle_deg": 18},
        {"type": "car_row", "pos": [45, 0, 0], "count": 1, "height": 1.2},
    ],
}
# Each case's stage and course.
RESET_CASES: dict[str, tuple[str, dict[str, Any] | None]] = {
    "flat_ground": ("A", None),
    "stage_f": ("F", None),
    "ramp_and_box": ("F", RAMP_AND_BOX),
    "stage_d": ("D", None),
}
# The cases an earlier build without Stage D can time.
BEFORE_CASES = ("flat_ground", "stage_f", "ramp_and_box")
# Each speed path's stage; "stage_a_before" runs on the earlier build.
SPEED_PATHS = {
    "stage_a_before": "A",
    "stage_a_after": "A",
    "stage_d_after": "D",
    "stage_f_after": "F",
}


def on_earlier_build(pythonpath: str, function: str, *args: Any) -> Any:  # noqa: ANN401
    """What `function` ("module.name") returns in its own interpreter on the build at
    `pythonpath`. The arguments and the result pass as JSON."""
    code = (
        "import importlib, json, sys\n"
        "module, name = sys.argv[1].rsplit('.', 1)\n"
        "function = getattr(importlib.import_module(module), name)\n"
        "print(json.dumps(function(*json.loads(sys.argv[2]))))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, function, json.dumps(args)],
        env={**os.environ, "PYTHONPATH": pythonpath},
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"measuring the earlier build failed:\n{result.stderr}")
    return json.loads(result.stdout)


def time_resets(case: str, cars: int, threads: int, resets: int) -> dict[str, float]:
    """Median milliseconds per car to reset a batch of `cars` in `case`."""
    from ninelives.mujoco_batch import MujocoCars
    from ninelives_sim import MujocoEval

    stage, course = RESET_CASES[case]
    config = load_sim_config(stage=stage)
    course_json = None if course is None else json.dumps(course)
    batch = MujocoCars(cars, config, threads)
    place_s, reset_s = [], []
    for reset in range(resets + 1):
        started = time.perf_counter()
        flights = MujocoEval("off", config, cars, reset * cars, course_json=course_json)
        ready = time.perf_counter()
        batch.place(flights)
        placed = time.perf_counter()
        if reset > 0:
            place_s.append(placed - ready)
            reset_s.append(placed - started)
    return {
        "place_ms_per_car": 1e3 * statistics.median(place_s) / cars,
        "reset_ms_per_car": 1e3 * statistics.median(reset_s) / cars,
    }


def measure(
    before: str | None, cars: list[int], repeats: int, seconds: float, threads: int, resets: int
) -> dict[str, Any]:
    """The report. Without `before`, only this build is measured."""
    machine = machine_details()
    paths = [path for path in SPEED_PATHS if before is not None or path != "stage_a_before"]
    runs: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for _ in range(repeats):
        for count in cars:
            for path in paths:
                args = ("cpp_with_rules", count, min(threads, count), seconds)
                if path == "stage_a_before":
                    function = "ninelives.measure_mujoco_batch.measure_once"
                    run = on_earlier_build(before, function, *args)
                else:
                    run = run_in_fresh_process(measure_once, *args, SPEED_PATHS[path])
                run["load_average"] = list(os.getloadavg())
                runs.setdefault((path, count), []).append(run)
    reset_cars = max(cars) if max(cars) < RESET_CARS else RESET_CARS
    reset: dict[str, Any] = {"cars": reset_cars, "resets_timed": resets}
    if before is not None:
        function = "ninelives.measure_course_speed.time_resets"
        reset["before"] = {
            case: on_earlier_build(before, function, case, reset_cars, threads, resets)
            for case in BEFORE_CASES
        }
    reset["after"] = {
        case: run_in_fresh_process(time_resets, case, reset_cars, threads, resets)
        for case in RESET_CASES
    }
    return {
        "unit": "car control steps per second (one control step is two physics steps)",
        "machine": {**machine, "mujoco": mujoco_version()},
        "threads": threads,
        "seconds_per_repeat": seconds,
        "speed": {path: [summarize(count, runs[path, count]) for count in cars] for path in paths},
        "reset": reset,
    }


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--before", help="PYTHONPATH that imports the earlier build")
    parser.add_argument("--cars", type=int, nargs="+", default=list(CARS))
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=5.0, help="timed, per repeat")
    parser.add_argument("--threads", type=int, default=performance_cores())
    parser.add_argument("--resets", type=int, default=RESETS)
    parser.add_argument(
        "--out", type=Path, default=REPO_ROOT / "results" / "mujoco_stage_d_speed.json"
    )
    args = parser.parse_args(argv)
    counts = (*args.cars, args.repeats, args.threads, args.resets)
    if min(counts) < 1 or not args.seconds > 0.0:
        parser.error("--cars, --repeats, --threads, --resets and --seconds must be above zero")
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    report = measure(args.before, args.cars, args.repeats, args.seconds, args.threads, args.resets)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    for path, results in report["speed"].items():
        speeds = ", ".join(f"{r['cars']} cars {r['steps_per_second']:,.0f}" for r in results)
        print(f"{path}: {speeds}")
    for build in ("before", "after"):
        for case, times in report["reset"].get(build, {}).items():
            print(f"reset {build}, {case}: {times}")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

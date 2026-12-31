"""What courses and Stage F cost MuJoCo training: its speed, and the time to reset a car.

    PYTHONPATH=build/cpp/python python -m ninelives.measure_course_speed \\
        --before <PYTHONPATH of an earlier checkout's build>

Speed is `cpp_with_rules` of `ninelives.measure_mujoco_batch` (car control steps per
second, random actions, resets included): Stage A on the `--before` build and on this one,
and Stage F on this one, each repeat in a fresh process, the three interleaved.

Reset cost is per car, for every car of a batch reset at once: on flat ground, on Stage F,
and on Stage F flown on a course with a ramp and a box, which compiles a model for each
car. `place` is the C++ part; `reset` adds the Rust rules starting the episode.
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
}


def measure_before(pythonpath: str, cars: int, threads: int, seconds: float) -> dict[str, Any]:
    """`measure_once` of Stage A on the build at `pythonpath`, in its own interpreter."""
    code = (
        "import json, sys\n"
        "from ninelives.measure_mujoco_batch import measure_once\n"
        "cars, threads, seconds = int(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])\n"
        "print(json.dumps(measure_once('cpp_with_rules', cars, threads, seconds)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(cars), str(threads), str(seconds)],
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
    paths = ["stage_a_before", "stage_a_after", "stage_f_after"]
    if before is None:
        paths.remove("stage_a_before")
    runs: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for _ in range(repeats):
        for count in cars:
            for path in paths:
                used = min(threads, count)
                if path == "stage_a_before":
                    run = measure_before(before, count, used, seconds)
                else:
                    stage = "F" if path == "stage_f_after" else "A"
                    run = run_in_fresh_process(
                        measure_once, "cpp_with_rules", count, used, seconds, stage
                    )
                run["load_average"] = list(os.getloadavg())
                runs.setdefault((path, count), []).append(run)
    reset_cars = max(cars) if max(cars) < RESET_CARS else RESET_CARS
    return {
        "unit": "car control steps per second (one control step is two physics steps)",
        "machine": {**machine, "mujoco": mujoco_version()},
        "threads": threads,
        "seconds_per_repeat": seconds,
        "speed": {path: [summarize(count, runs[path, count]) for count in cars] for path in paths},
        "reset": {
            "cars": reset_cars,
            "resets_timed": resets,
            **{
                case: run_in_fresh_process(time_resets, case, reset_cars, threads, resets)
                for case in RESET_CASES
            },
        },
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
        "--out", type=Path, default=REPO_ROOT / "results" / "mujoco_course_speed.json"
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
    for case in RESET_CASES:
        print(f"reset, {case}: {report['reset'][case]}")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

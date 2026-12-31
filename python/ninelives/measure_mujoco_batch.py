"""How fast many cars step, in car control steps per second (one is two physics steps).

    PYTHONPATH=build/cpp/python python -m ninelives.measure_mujoco_batch \\
        --out results/mujoco_batch_speed.json

Four ways of stepping, each car count, each repeat in a fresh process, all on the same
number of threads:

- `cpp`: the C++ batch alone (`ninelives_mujoco.Batch`), cars resting on their wheels;
- `cpp_with_rules`: the MuJoCo training environment, with the Rust observations, rewards
  and episode resets, flying random actions;
- `mujoco_batch`: MuJoCo's own `mujoco.batch.Batch` from Python on the same car resting.
  It runs `mj_step` only, without the car's valves, air, drag, tyre or drive rules, so it
  is not like for like with `cpp`;
- `rapier`: the Rust training environment (`BatchedSim`), flying the same random actions
  as `cpp_with_rules`.
"""

import argparse
import json
import os
import platform
import resource
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from ninelives.env import batched_sim, performance_cores
from ninelives.measure_speed import (
    machine_details,
    peak_memory_bytes,
    run_in_fresh_process,
    summarize,
)
from ninelives.sim_config import REPO_ROOT, load_sim_config
from ninelives_sim import mujoco_command_fields, nozzle_names, physics_dt_s

PATHS = ("cpp", "cpp_with_rules", "mujoco_batch", "rapier")
CARS = (1, 64, 512)
CONTROL_DT_S = 1.0 / 60.0
PHYSICS_STEPS = round(CONTROL_DT_S / physics_dt_s())
# Control steps before the clock starts, and between looks at it.
WARMUP_STEPS = 20
CHUNK_STEPS = 10
RESTING_HEIGHT_M = 0.6
SEED = 0


def cpp_stepper(cars: int, threads: int) -> Callable[[], None]:
    """One control step of the C++ batch alone."""
    from ninelives.mujoco_batch import MujocoCars

    batch = MujocoCars(cars, load_sim_config(), threads)
    placements = np.zeros((cars, 15), dtype=np.float32)
    placements[:, 1] = RESTING_HEIGHT_M
    placements[:, 6] = 1.0
    placements[:, 13] = 260.0
    batch.batch.place(np.ones(cars, dtype=bool), placements)
    width = sum(size for _, size in mujoco_command_fields())
    commands = np.zeros((cars, width), dtype=np.float32)
    active = np.ones(cars, dtype=bool)

    def step() -> None:
        for _ in range(PHYSICS_STEPS):
            batch.batch.step(commands, active, batch.rows)

    return step


def environment_stepper(
    simulator: str, cars: int, threads: int, stage: str = "A"
) -> Callable[[], None]:
    """One control step of a training environment with random actions, resets included."""
    sim = batched_sim(simulator, cars, load_sim_config(stage=stage), SEED, threads=threads)
    sim.reset()
    # A fixed cycle of actions, so drawing them is not timed.
    shape = (64, cars, len(nozzle_names()))
    actions = np.random.default_rng(SEED).uniform(-1.0, 1.0, shape).astype(np.float32)
    count = 0

    def step() -> None:
        nonlocal count
        sim.step(actions[count % len(actions)])
        count += 1

    return step


def mujoco_batch_stepper(cars: int, threads: int) -> Callable[[], None]:
    """One control step of `mujoco.batch` on the bench scene's car, at rest."""
    import mujoco
    from mujoco.batch import Batch

    from ninelives.mujoco_bench_scene import START_KEY, bench_scene

    model = mujoco.MjModel.from_xml_string(bench_scene())
    batch = Batch(model, nsim=cars, nthread=threads)
    batch.bind("qpos")[:] = model.key(START_KEY).qpos

    def step() -> None:
        batch.step(nstep=PHYSICS_STEPS)

    return step


def stepper(path: str, cars: int, threads: int, stage: str) -> Callable[[], None]:
    if path == "cpp":
        return cpp_stepper(cars, threads)
    if path == "mujoco_batch":
        return mujoco_batch_stepper(cars, threads)
    simulator = "rapier" if path == "rapier" else "mujoco"
    return environment_stepper(simulator, cars, threads, stage)


def measure_once(
    path: str, cars: int, threads: int, seconds: float, stage: str = "A"
) -> dict[str, Any]:
    """Steps `cars` cars on `path` for at least `seconds`, the environments on `stage`.
    Call it in a fresh process."""
    step = stepper(path, cars, threads, stage)
    for _ in range(WARMUP_STEPS):
        step()
    steps = 0
    started = time.perf_counter()
    elapsed = 0.0
    while elapsed < seconds:
        for _ in range(CHUNK_STEPS):
            step()
        steps += CHUNK_STEPS
        elapsed = time.perf_counter() - started
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return {
        "steps": steps * cars,
        "seconds": elapsed,
        "steps_per_second": steps * cars / elapsed,
        "peak_memory_bytes": peak_memory_bytes(usage.ru_maxrss, platform.system()),
    }


def measure(cars: list[int], repeats: int, seconds: float, threads: int) -> dict[str, Any]:
    """The report: every path at every car count, the repeats interleaved."""
    machine = machine_details()
    runs: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for _ in range(repeats):
        for count in cars:
            for path in PATHS:
                run = run_in_fresh_process(measure_once, path, count, min(threads, count), seconds)
                runs.setdefault((path, count), []).append(run)
    return {
        "unit": "car control steps per second (one control step is two physics steps)",
        "machine": {**machine, "mujoco": mujoco_version()},
        "threads": threads,
        "seconds_per_repeat": seconds,
        "load_average_at_end": list(os.getloadavg()),
        "results": {
            path: [
                {**summarize(count, runs[path, count]), "threads": min(threads, count)}
                for count in cars
            ]
            for path in PATHS
        },
    }


def mujoco_version() -> str:
    import mujoco

    return mujoco.__version__


def table(report: dict[str, Any]) -> str:
    """The medians as a Markdown table."""
    cars = [result["cars"] for result in report["results"][PATHS[0]]]
    lines = [
        "| Path | " + " | ".join(f"{count} cars" for count in cars) + " |",
        "|---|" + "---:|" * len(cars),
    ]
    for path, results in report["results"].items():
        speeds = " | ".join(f"{result['steps_per_second']:,.0f}" for result in results)
        lines.append(f"| `{path}` | {speeds} |")
    return "\n".join(lines)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cars", type=int, nargs="+", default=list(CARS))
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=5.0, help="timed, per repeat")
    parser.add_argument("--threads", type=int, default=performance_cores())
    parser.add_argument(
        "--out", type=Path, default=REPO_ROOT / "results" / "mujoco_batch_speed.json"
    )
    args = parser.parse_args(argv)
    if min(*args.cars, args.repeats, args.threads) < 1 or not args.seconds > 0.0:
        parser.error("--cars, --repeats, --threads and --seconds must be above zero")
    return args


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    report = measure(args.cars, args.repeats, args.seconds, args.threads)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(table(report))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

"""Measures training speed and memory for a given number of cars.

    python -m ninelives.measure_speed --cars 64 1024 4096

Each measurement runs real PPO training (rollouts and updates) in a fresh process, so
one car count's peak memory does not carry into the next. The result, with machine
details, goes to results/training_speed.json. `--before` writes an earlier report and
this one side by side. Exits 1 if the repeats of any car count
differ by more than `ALLOWED_SPREAD`.
"""

import argparse
import hashlib
import json
import math
import multiprocessing
import os
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import torch
from stable_baselines3.common.callbacks import BaseCallback

from ninelives.callbacks import CurriculumCallback, FiniteCheckCallback
from ninelives.env import performance_cores
from ninelives.provenance import git_sha
from ninelives.sim_config import REPO_ROOT
from ninelives.train import make_vec_env, new_run
from ninelives.train_config import TrainConfig, load_train_config

# The repeats of one car count agree when (max − min) / median is at most this.
ALLOWED_SPREAD = 0.10
# Updates run before the timed ones: the first pays one-off start-up costs.
WARMUP_UPDATES = 1
NOTE = (
    "Timed: PPO training, each update's rollout and optimisation, with the finite-check and "
    "curriculum callbacks. Not timed: start-up, the warm-up updates, evals and checkpoint "
    "saves. A step is one 60 Hz control step of one car, not a 120 Hz physics step. Peak "
    "memory is the training process's largest resident size, start-up included."
)


class TimerCallback(BaseCallback):
    """Records the clock at the start and end of each rollout and at the end of training."""

    def __init__(self) -> None:
        super().__init__()
        self.rollout_starts: list[float] = []
        self.rollout_ends: list[float] = []
        self.ended_at = 0.0

    def _on_step(self) -> bool:
        return True

    def _on_rollout_start(self) -> None:
        self.rollout_starts.append(time.perf_counter())

    def _on_rollout_end(self) -> None:
        self.rollout_ends.append(time.perf_counter())

    def _on_training_end(self) -> None:
        self.ended_at = time.perf_counter()


def timed_updates(min_steps: int, cars: int, n_steps: int) -> int:
    """How many whole updates it takes to time at least `min_steps` steps."""
    return max(1, math.ceil(min_steps / (cars * n_steps)))


def timed_seconds(rollout_starts: list[float], ended_at: float) -> float:
    """Seconds from the first rollout after the warm-up to the end of training."""
    return ended_at - rollout_starts[WARMUP_UPDATES]


def update_seconds(
    rollout_starts: list[float], rollout_ends: list[float], ended_at: float
) -> float:
    """Seconds spent after the warm-up between each rollout's end and what follows it: the
    next rollout or the end of training. That is the PPO update."""
    followers = [*rollout_starts[1:], ended_at]
    gaps = [follower - end for end, follower in zip(rollout_ends, followers, strict=True)]
    return sum(gaps[WARMUP_UPDATES:])


def policy_sha256(policy: torch.nn.Module) -> str:
    """A hash of every policy parameter, equal only for bit-equal weights."""
    weights = torch.nn.utils.parameters_to_vector(policy.parameters()).detach()
    return hashlib.sha256(weights.numpy().tobytes()).hexdigest()


def peak_memory_bytes(max_rss: int, system: str) -> int:
    """`ru_maxrss` in bytes: macOS reports bytes, Linux KiB."""
    return max_rss if system == "Darwin" else max_rss * 1024


def measure_once(
    config_path: Path, cars: int, min_steps: int, torch_threads: int | None = None
) -> dict[str, Any]:
    """Trains `cars` cars as train.py would and returns the timed steps, seconds, speed,
    update time, a hash of the learned policy and this process's peak memory.
    `torch_threads` replaces torch's thread count. Call it in a fresh process."""
    if torch_threads is not None:
        torch.set_num_threads(torch_threads)
    config = load_train_config(config_path)
    config.ppo.n_envs = cars
    # Otherwise new_run first runs a PD eval, which is not part of training speed.
    config.curriculum_unlock_on_pd = False
    updates = timed_updates(min_steps, cars, config.ppo.n_steps)
    env = make_vec_env(config)
    timer = TimerCallback()
    with tempfile.TemporaryDirectory() as run_dir:
        model, state = new_run(config, env, Path(run_dir))
        env.set_stage_mix(state.curriculum.mix())
        model.learn(
            total_timesteps=cars * config.ppo.n_steps * (WARMUP_UPDATES + updates),
            callback=[
                timer,
                FiniteCheckCallback(),
                CurriculumCallback(state, config.curriculum_promote_on == "training"),
            ],
            tb_log_name="ppo",
        )
        model.logger.close()
    steps = cars * config.ppo.n_steps * updates
    seconds = timed_seconds(timer.rollout_starts, timer.ended_at)
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return {
        "steps": steps,
        "seconds": seconds,
        "steps_per_second": steps / seconds,
        "update_seconds": update_seconds(timer.rollout_starts, timer.rollout_ends, timer.ended_at),
        "policy_sha256": policy_sha256(model.policy),
        "peak_memory_bytes": peak_memory_bytes(usage.ru_maxrss, platform.system()),
        "torch_threads": torch.get_num_threads(),
    }


def measure_in_fresh_process(
    config_path: Path, cars: int, min_steps: int, torch_threads: int | None = None
) -> dict[str, Any]:
    """`measure_once` in its own newly started interpreter."""
    context = multiprocessing.get_context("spawn")
    with ProcessPoolExecutor(max_workers=1, mp_context=context) as pool:
        return pool.submit(measure_once, config_path, cars, min_steps, torch_threads).result()


def summarize(cars: int, repeats: list[dict[str, Any]]) -> dict[str, Any]:
    """One car count's result: its repeats, median speed, largest peak memory and
    whether the repeats agree."""
    speeds = [repeat["steps_per_second"] for repeat in repeats]
    median = statistics.median(speeds)
    spread = (max(speeds) - min(speeds)) / median
    return {
        "cars": cars,
        "steps_per_second": median,
        "peak_memory_bytes": max(repeat["peak_memory_bytes"] for repeat in repeats),
        "spread": spread,
        "agrees": spread <= ALLOWED_SPREAD,
        "repeats": repeats,
    }


def cpu_name() -> str:
    """The processor's model name, or "unknown"."""
    try:
        if platform.system() == "Darwin":
            return subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except (OSError, subprocess.CalledProcessError):
        pass
    return "unknown"


def machine_details() -> dict[str, Any]:
    """The hardware and software a speed depends on; nothing that names the user."""
    system = platform.system()
    release = platform.mac_ver()[0] if system == "Darwin" else platform.release()
    return {
        "cpu": cpu_name(),
        "logical_cores": os.cpu_count(),
        "performance_cores": performance_cores(),
        "total_memory_bytes": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
        "os": f"{'macOS' if system == 'Darwin' else system} {release}",
        "arch": platform.machine(),
        "python": platform.python_version(),
        "torch": version("torch"),
        "numpy": version("numpy"),
        "stable_baselines3": version("stable-baselines3"),
        "rayon_num_threads": os.environ.get("RAYON_NUM_THREADS"),
        "load_average_at_start": list(os.getloadavg()),
    }


def recorded_path(path: Path) -> str:
    """The config's path from the repo root, or only its name if it is outside."""
    resolved = path.resolve()
    if resolved.is_relative_to(REPO_ROOT.resolve()):
        return resolved.relative_to(REPO_ROOT.resolve()).as_posix()
    return resolved.name


def settings(config: TrainConfig) -> dict[str, Any]:
    """The PPO settings every car count shares."""
    ppo = asdict(config.ppo)
    del ppo["n_envs"]  # set per car count
    return ppo


def differences(before: dict[str, Any], report: dict[str, Any], cars: list[int]) -> list[str]:
    """The settings in which an earlier report differs from this run, which would make
    their speeds not comparable."""
    names = [key for key in ("config", "seed", "ppo", "min_steps") if before[key] != report[key]]
    if [row["cars"] for row in before["results"]] != cars:
        names.insert(0, "cars")
    return names


def table(results: list[dict[str, Any]]) -> str:
    """The results as a short text table."""
    lines = [f"{'cars':>8} {'steps/s':>10} {'peak MB':>9} {'spread':>7}  agrees"]
    for row in results:
        lines.append(
            f"{row['cars']:>8} {row['steps_per_second']:>10.0f} "
            f"{row['peak_memory_bytes'] / 1e6:>9.0f} {row['spread']:>7.1%}  "
            f"{'yes' if row['agrees'] else 'NO'}"
        )
    return "\n".join(lines)


def at_least(minimum: int) -> Any:  # noqa: ANN401 (argparse type function)
    """An argparse type: a whole number no smaller than `minimum`."""

    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
        if value < minimum:
            raise argparse.ArgumentTypeError(f"must be at least {minimum}, not {value}")
        return value

    return parse


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """The command line (`argv`, or the real one when None)."""
    parser = argparse.ArgumentParser(description="Measure training speed and memory.")
    parser.add_argument(
        "--cars", type=at_least(1), nargs="+", required=True, help="numbers of cars"
    )
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "configs/train/base.yaml")
    parser.add_argument("--repeats", type=at_least(2), default=3, help="runs per car count")
    parser.add_argument(
        "--min-steps", type=at_least(1), default=1_000_000, help="steps timed per run, at least"
    )
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results/training_speed.json")
    parser.add_argument(
        "--before",
        type=Path,
        help='an earlier report: --out then holds {"before": that, "after": this run}',
    )
    args = parser.parse_args(argv)
    if len(set(args.cars)) != len(args.cars):
        parser.error("--cars lists a number twice")
    return args


def main(argv: list[str] | None = None) -> int:
    """Measures every car count, writes the results file and returns the exit code."""
    args = parse_args(argv)
    config = load_train_config(args.config)
    report: dict[str, Any] = {
        "note": NOTE,
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_sha": git_sha(),
        "config": recorded_path(args.config),
        "seed": config.seed,
        "ppo": settings(config),
        "warmup_updates": WARMUP_UPDATES,
        "min_steps": args.min_steps,
        "allowed_spread": ALLOWED_SPREAD,
        "machine": machine_details(),
    }
    before = None
    if args.before is not None:
        before = json.loads(args.before.read_text())
        if "before" in before and "after" in before:
            print(
                f"{args.before} is already a combined before/after file: "
                "--before needs a single report",
                file=sys.stderr,
            )
            raise SystemExit(2)
        # Through JSON, as the earlier report went. Checked first: measuring takes minutes.
        different = differences(before, json.loads(json.dumps(report)), args.cars)
        if different:
            print(
                f"{args.before} is not comparable: different {', '.join(different)}",
                file=sys.stderr,
            )
            raise SystemExit(2)
    repeats: dict[int, list[dict[str, Any]]] = {cars: [] for cars in args.cars}
    # Repeats outside, car counts inside: slow drift of the machine hits every count.
    for repeat in range(args.repeats):
        for cars in args.cars:
            run = measure_in_fresh_process(args.config, cars, args.min_steps)
            repeats[cars].append(run)
            print(
                f"repeat {repeat + 1}/{args.repeats}, {cars} cars: "
                f"{run['steps_per_second']:.0f} steps/s",
                flush=True,
            )
    # The same in every run, so it belongs to the machine.
    threads = [run.pop("torch_threads") for runs in repeats.values() for run in runs]
    report["machine"]["torch_threads"] = threads[0]
    report["results"] = [summarize(cars, repeats[cars]) for cars in args.cars]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    written = report if before is None else {"before": before, "after": report}
    args.out.write_text(json.dumps(written, indent=2) + "\n")
    print(table(report["results"]))
    return 0 if all(row["agrees"] for row in report["results"]) else 1


if __name__ == "__main__":
    sys.exit(main())

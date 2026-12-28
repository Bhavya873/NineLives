"""Profiles one training round and splits its time.

    python -m ninelives.profile_round --cars 4096

One `learn()` call runs three rounds (a round is one rollout and the PPO update after it):
a warm-up, a round under `cProfile`, and a round without it, which shows what the profiler
costs and how busy the cores are. Writes results/training_profile.json and, beside it, the
profile it was computed from (.prof, readable with `pstats`). Every share comes from each
function's own time in that saved file.
"""

import argparse
import cProfile
import json
import marshal
import pstats
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import torch

from ninelives.callbacks import CurriculumCallback, FiniteCheckCallback
from ninelives.measure_speed import at_least, machine_details, recorded_path, settings
from ninelives.provenance import git_sha
from ninelives.sim_config import REPO_ROOT
from ninelives.train import make_vec_env, new_run
from ninelives.train_config import load_train_config

# The rounds of the one `learn()` call, in order.
ROUNDS = ("warmup", "profiled", "unprofiled")
CATEGORIES = ("simulation", "network", "python", "waiting")
# A key of `pstats`: file, line and function name.
Function = tuple[str, int, str]
# Where `cProfile` files a C function.
C_FILE = "~"
# C functions that block the calling thread.
WAITING_NAMES = (
    "method 'acquire' of '_thread.",
    "method '__enter__' of '_thread.",
    "built-in method time.sleep",
    "built-in method select.",
    "of 'select.",
)
NETWORK_FILES = (
    "stable_baselines3/common/policies.py",
    "stable_baselines3/common/distributions.py",
    "stable_baselines3/common/torch_layers.py",
)
POLICY_FILE = NETWORK_FILES[0]
# The policy calls a rollout makes.
ROLLOUT_NETWORK_CALLS = ("forward", "predict_values")
LABELS = {
    "simulation": "simulation (BatchedSim)",
    "network_rollout": "network during the rollout",
    "network_update": "network during the update",
    "waiting": "waiting",
}
NOTE = (
    "A round is one rollout and the PPO update after it, with the finite-check and curriculum "
    "callbacks. Shares are each function's own time in the profiled round, from the saved "
    ".prof file, over that round's wall time. A C function counts for the Python function "
    "that called it. Simulation is the BatchedSim calls, including Rust's array packing, "
    "episode restarts and the main thread's wait for Rust's workers. Network is torch and "
    "SB3's policy code and PPO.train, optimiser and autograd included. cProfile slows code "
    "that makes many small calls, which raises the Python share. Core use comes from the "
    "unprofiled round: CPU seconds / (wall seconds x logical cores); spinning torch threads "
    "count as busy."
)


def short_path(file: str) -> str:
    """`file` from its package root, so a saved profile names no one's folders."""
    if file == C_FILE or file.startswith("<"):
        return file
    path = Path(file).as_posix()
    for marker in ("/site-packages/", "/dist-packages/"):
        if marker in path:
            return path.split(marker, 1)[1]
    package_root = (REPO_ROOT / "python").as_posix() + "/"
    if path.startswith(package_root):
        return path.removeprefix(package_root)
    stdlib = f"/lib/python{sys.version_info.major}.{sys.version_info.minor}/"
    if stdlib in path:
        return "stdlib/" + path.split(stdlib, 1)[1]
    return Path(path).name


def added(first: tuple, second: tuple) -> tuple:
    """Two `pstats` count-and-time tuples added up."""
    return tuple(a + b for a, b in zip(first, second, strict=True))


def shorten_paths(stats: dict[Function, tuple]) -> dict[Function, tuple]:
    """`stats` with every path shortened, in the functions and in their callers. Functions
    that then share a key are added together."""
    short: dict[Function, tuple] = {}
    for (file, line, name), (*totals, callers) in stats.items():
        key = (short_path(file), line, name)
        old_totals, short_callers = None, {}
        if key in short:
            *old_totals, short_callers = short[key]
        for (caller_file, caller_line, caller_name), counts in callers.items():
            caller = (short_path(caller_file), caller_line, caller_name)
            previous = short_callers.get(caller)
            short_callers[caller] = counts if previous is None else added(previous, counts)
        sums = tuple(totals) if old_totals is None else added(tuple(old_totals), tuple(totals))
        short[key] = (*sums, short_callers)
    return short


def save_stats(stats: dict[Function, tuple], path: Path) -> None:
    """Writes `stats` as `cProfile.Profile.dump_stats` does, which `pstats` reads. That
    method would rebuild the stats and so bring the full paths back."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as file:
        marshal.dump(stats, file)


def fixed_category(function: Function) -> str | None:
    """The category a function has whoever calls it: simulation or waiting, else None."""
    file, _, name = function
    if file != C_FILE:
        return None
    if "BatchedSim" in name:
        return "simulation"
    if any(marker in name for marker in WAITING_NAMES):
        return "waiting"
    return None


def python_category(function: Function) -> str:
    """Network or Python, for a function written in Python."""
    file, _, name = function
    if file.startswith("torch/") and not file.startswith("torch/utils/tensorboard/"):
        return "network"
    if file in NETWORK_FILES or (file == "stable_baselines3/ppo/ppo.py" and name == "train"):
        return "network"
    return "python"


def owners(
    function: Function, stats: dict[Function, tuple], seen: frozenset[Function] = frozenset()
) -> dict[Function, float]:
    """Which functions answer for `function`'s own time, as fractions that add to 1. A
    Python function answers for itself; a C function passes its time to its callers, split
    by the time `pstats` records for each."""
    if function[0] != C_FILE or fixed_category(function) or function not in stats:
        return {function: 1.0}
    seen = seen | {function}
    callers = {key: value for key, value in stats[function][4].items() if key not in seen}
    # By own time; by number of calls where that is all zero.
    column = 2 if any(value[2] for value in callers.values()) else 0
    total = sum(value[column] for value in callers.values())
    if not total:
        return {function: 1.0}
    result: dict[Function, float] = {}
    for caller, value in callers.items():
        for owner, fraction in owners(caller, stats, seen).items():
            result[owner] = result.get(owner, 0.0) + fraction * value[column] / total
    return result


def analyze(stats: dict[Function, tuple], wall_seconds: float) -> dict[str, Any]:
    """The split of a profiled round that took `wall_seconds`: seconds and share of each
    category, what the profile does not account for, the three largest costs and the
    largest Python functions."""
    totals = dict.fromkeys(CATEGORIES, 0.0)
    python_functions: dict[Function, float] = {}
    for function, (_, _, own_seconds, _, _) in stats.items():
        fixed = fixed_category(function)
        if fixed:
            totals[fixed] += own_seconds
            continue
        for owner, fraction in owners(function, stats).items():
            seconds = own_seconds * fraction
            category = fixed_category(owner) or python_category(owner)
            totals[category] += seconds
            if category == "python":
                python_functions[owner] = python_functions.get(owner, 0.0) + seconds

    def part(seconds: float) -> dict[str, float]:
        return {"seconds": seconds, "share": seconds / wall_seconds}

    def described(function: Function, seconds: float) -> dict[str, Any]:
        file, line, name = function
        return {"file": file, "line": line, "function": name, **part(seconds)}

    rollout_network = sum(
        value[3]
        for (file, _, name), value in stats.items()
        if file == POLICY_FILE and name in ROLLOUT_NETWORK_CALLS
    )
    ranked = sorted(python_functions.items(), key=lambda item: item[1], reverse=True)
    costs = [
        {"cost": LABELS["simulation"], **part(totals["simulation"])},
        {"cost": LABELS["network_rollout"], **part(rollout_network)},
        {"cost": LABELS["network_update"], **part(totals["network"] - rollout_network)},
        {"cost": LABELS["waiting"], **part(totals["waiting"])},
    ]
    for function, seconds in ranked:
        row = described(function, seconds)
        costs.append({"cost": f"Python: {row['function']} ({row['file']})", **row})
    costs.sort(key=lambda row: row["seconds"], reverse=True)
    return {
        "shares": {category: part(totals[category]) for category in CATEGORIES},
        "unaccounted": part(wall_seconds - sum(totals.values())),
        "top_costs": costs[:3],
        "largest_python_function": described(*ranked[0]) if ranked else None,
        "python_functions": [described(*item) for item in ranked[:10]],
    }


class RoundTimer:
    """Times each round's rollout and update, and profiles the second round. It wraps the
    model's two methods, so the profile includes their own loops."""

    def __init__(self, model: Any) -> None:  # noqa: ANN401 (SB3's PPO)
        self.profiler = cProfile.Profile()
        self.rounds: dict[str, dict[str, float]] = {name: {} for name in ROUNDS}
        self.index = 0
        self.started_at = 0.0
        self.collect_rollouts = model.collect_rollouts
        self.train = model.train
        model.collect_rollouts = self.rollout
        model.train = self.update

    def rollout(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        """`collect_rollouts`, which starts a round."""
        self.started_at = time.perf_counter()
        if ROUNDS[self.index] == "profiled":
            self.profiler.enable()
        return self.timed("rollout", self.collect_rollouts, *args, **kwargs)

    def update(self) -> None:
        """`train`, which ends a round."""
        self.timed("update", self.train)
        if ROUNDS[self.index] == "profiled":
            self.profiler.disable()
        self.rounds[ROUNDS[self.index]]["round_seconds"] = time.perf_counter() - self.started_at
        self.index += 1

    def timed(self, part: str, function: Callable, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        """Runs `function`, recording its wall and process CPU seconds as `part`."""
        wall, cpu = time.perf_counter(), time.process_time()
        result = function(*args, **kwargs)
        times = self.rounds[ROUNDS[self.index]]
        times[f"{part}_seconds"] = time.perf_counter() - wall
        times[f"{part}_cpu_seconds"] = time.process_time() - cpu
        return result


def core_use(times: dict[str, float], cores: int) -> dict[str, float]:
    """The share of all cores' time the process used in the rollout and in the update."""
    return {
        part: times[f"{part}_cpu_seconds"] / (times[f"{part}_seconds"] * cores)
        for part in ("rollout", "update")
    }


def profile_rounds(config_path: Path, cars: int, profile_path: Path) -> dict[str, Any]:
    """Trains three rounds as train.py would, saves the second one's profile to
    `profile_path` and returns the report."""
    started = datetime.now(UTC).isoformat(timespec="seconds")
    sha = git_sha()
    machine = machine_details()
    config = load_train_config(config_path)
    config.ppo.n_envs = cars
    # Otherwise new_run first runs a PD eval, which is not part of a round.
    config.curriculum_unlock_on_pd = False
    env = make_vec_env(config)
    with tempfile.TemporaryDirectory() as run_dir:
        model, state = new_run(config, env, Path(run_dir))
        env.set_stage_mix(state.curriculum.mix())
        timer = RoundTimer(model)
        model.learn(
            total_timesteps=cars * config.ppo.n_steps * len(ROUNDS),
            callback=[
                FiniteCheckCallback(),
                CurriculumCallback(state, config.curriculum_promote_on == "training"),
            ],
            tb_log_name="ppo",
        )
        model.logger.close()
    machine["torch_threads"] = torch.get_num_threads()

    timer.profiler.create_stats()
    save_stats(shorten_paths(timer.profiler.stats), profile_path)
    saved = pstats.Stats(str(profile_path)).stats
    return {
        "note": NOTE,
        "started_utc": started,
        "git_sha": sha,
        "config": recorded_path(config_path),
        "cars": cars,
        "seed": config.seed,
        "ppo": settings(config),
        "machine": machine,
        "round_steps": cars * config.ppo.n_steps,
        "profile": profile_path.name,
        "rounds": {name: timer.rounds[name] for name in ROUNDS[1:]},
        "core_use": core_use(timer.rounds["unprofiled"], machine["logical_cores"]),
        **analyze(saved, timer.rounds["profiled"]["round_seconds"]),
    }


def table(report: dict[str, Any]) -> str:
    """The split and the three largest costs as a short text table."""
    parts = {**report["shares"], "unaccounted": report["unaccounted"]}
    lines = [
        f"{name:<12} {row['seconds']:>8.2f} s {row['share']:>7.1%}" for name, row in parts.items()
    ]
    lines.append("largest costs:")
    lines += [f"  {row['share']:>6.1%}  {row['cost']}" for row in report["top_costs"]]
    return "\n".join(lines)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """The command line (`argv`, or the real one when None)."""
    parser = argparse.ArgumentParser(description="Profile one training round.")
    parser.add_argument("--cars", type=at_least(1), required=True, help="number of cars")
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "configs/train/base.yaml")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "results/training_profile.json",
        help="report file; the profile goes beside it as .prof",
    )
    args = parser.parse_args(argv)
    if args.out.suffix == ".prof":
        parser.error("--out names the report, not the profile")
    return args


def main(argv: list[str] | None = None) -> int:
    """Profiles, writes both files and returns the exit code."""
    args = parse_args(argv)
    report = profile_rounds(args.config, args.cars, args.out.with_suffix(".prof"))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Compares numbers of cars by the score reached in the same training time.

    python -m ninelives.compare_cars --cars 64 512 4096 --minutes 2

Each run is train.py's training, callbacks and evals included, in a fresh process, stopped
when its minutes are up. The policy of the last update that finished in time is scored on
the config's first stage. The report, with `chosen_cars` from `chosen_count`, goes to
results/cars_by_score.json after every run; `chosen_cars` stays null until all are done.
"""

import argparse
import json
import math
import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stable_baselines3.common.callbacks import BaseCallback

from ninelives.eval import evaluate
from ninelives.measure_speed import (
    at_least,
    machine_details,
    recorded_path,
    run_in_fresh_process,
    settings,
)
from ninelives.provenance import git_sha
from ninelives.rollout import checkpoint_policy_json
from ninelives.run_files import RunState
from ninelives.sim_config import REPO_ROOT
from ninelives.train import learn_and_save, make_vec_env, new_run
from ninelives.train_config import (
    MAX_CARS,
    SCENARIO_STAGE,
    TrainConfig,
    load_train_config,
)

# Not the final test seeds (0–999), the training validation seeds or the block
# docs/plans/tracked-runs.md reserves.
EVAL_SEED = 1_500_000
EVAL_EPISODES = 1000
NOTE = (
    "Each run trains for `minutes` of wall time from the start of training, checkpoint evals "
    "included. Scored: the policy of the last update finished in that time, on the eval stage "
    "at its hardest level without randomization. spread is max - min of the success rates. "
    "Another count replaces default_cars only if its median beats the default's by more than "
    "the larger spread; chosen_cars is the passing count with the highest median, else "
    "default_cars, and null while runs are missing."
)


class TimeBudgetCallback(BaseCallback):
    """Stops training after `seconds` and keeps the policy of the last update that finished
    within them. An update has finished when the next rollout starts."""

    def __init__(
        self, seconds: float, state: RunState, clock: Callable[[], float] = time.monotonic
    ) -> None:
        super().__init__()
        self.seconds = seconds
        self.state = state
        self.clock = clock
        self.started_at = 0.0
        self.rollouts_started = 0
        self.timed_out = False
        self.scored: dict[str, Any] | None = None

    def _on_training_start(self) -> None:
        self.started_at = self.clock()

    def _on_rollout_start(self) -> None:
        updates = self.rollouts_started
        self.rollouts_started += 1
        elapsed = self.clock() - self.started_at
        if updates == 0 or elapsed > self.seconds:
            return
        normalizer = self.model.get_vec_normalize_env()
        self.scored = {
            "policy_json": checkpoint_policy_json(self.model, normalizer),
            "steps": self.num_timesteps,
            "updates": updates,
            "seconds": elapsed,
            "unlocked_stages": self.state.curriculum.unlocked_stages(),
        }

    def _on_step(self) -> bool:
        self.timed_out = self.clock() - self.started_at >= self.seconds
        return not self.timed_out

    def result(self) -> dict[str, Any]:
        """The kept policy and where training stood; an error if the run cannot be compared."""
        if not self.timed_out:
            raise RuntimeError(
                "training ended before the time was up: lower --minutes or raise total_steps"
            )
        if self.scored is None:
            raise RuntimeError("no update finished in time: raise --minutes")
        return self.scored


def train_for_minutes(config: TrainConfig, minutes: float) -> dict[str, Any]:
    """Trains a new model for `minutes` and returns `TimeBudgetCallback.result`."""
    env = make_vec_env(config)
    with tempfile.TemporaryDirectory() as run_dir:
        model, state = new_run(config, env, Path(run_dir))
        env.set_stage_mix(state.curriculum.mix())
        budget = TimeBudgetCallback(60.0 * minutes, state)
        train_args = argparse.Namespace(max_minutes=None, resume=False)
        learn_and_save(train_args, config, model, state, Path(run_dir), [budget])
        model.logger.close()
    return budget.result()


def train_and_score(
    config_path: Path, cars: int, seed: int, minutes: float, episodes: int
) -> dict[str, Any]:
    """One run: trains `cars` cars from `seed` for `minutes` and scores the policy it had
    by then. Call it in a fresh process."""
    config = load_train_config(config_path)
    config.ppo.n_envs = cars
    config.seed = seed
    scored = train_for_minutes(config, minutes)
    report = evaluate(
        "ai",
        config.stages[0],
        config.mode,
        episodes,
        EVAL_SEED,
        policy_json=scored.pop("policy_json"),
        simulator=config.simulator,
        inputs=config.inputs,
    )
    return {"seed": seed, **scored, "eval": report["summary"]}


def summarize(cars: int, runs: list[dict[str, Any]]) -> dict[str, Any]:
    """One car count's result: its runs, their median success rate and its spread."""
    scores = [run["eval"]["success_rate"] for run in runs]
    return {
        "cars": cars,
        "success_rate": statistics.median(scores),
        "spread": max(scores) - min(scores),
        "runs": runs,
    }


def chosen_count(default: dict[str, Any], others: list[dict[str, Any]]) -> int:
    """The number of cars to use: the default unless another count's median score beats it
    by more than both counts' spreads."""
    passing = [
        row
        for row in others
        # Rounded so float error cannot turn a gain equal to the spread into a pass.
        if round(
            row["success_rate"] - default["success_rate"] - max(row["spread"], default["spread"]),
            9,
        )
        > 0
    ]
    return max(passing, key=lambda row: row["success_rate"], default=default)["cars"]


def table(results: list[dict[str, Any]]) -> str:
    """The results as a short text table."""
    lines = [f"{'cars':>8} {'success':>8} {'spread':>7}"]
    for row in results:
        lines.append(f"{row['cars']:>8} {row['success_rate']:>8.1%} {row['spread']:>7.1%}")
    return "\n".join(lines)


def positive_number(text: str) -> float:
    """An argparse type: a finite number above 0."""
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError(f"must be a finite number above 0, not {text}")
    return value


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """The command line (`argv`, or the real one when None)."""
    parser = argparse.ArgumentParser(description="Compare numbers of cars by score.")
    parser.add_argument(
        "--cars", type=at_least(1), nargs="+", required=True, help="numbers of cars"
    )
    parser.add_argument(
        "--minutes", type=positive_number, required=True, help="training time per run"
    )
    parser.add_argument("--repeats", type=at_least(3), default=3, help="runs per car count")
    parser.add_argument(
        "--episodes", type=at_least(1), default=EVAL_EPISODES, help="eval episodes per run"
    )
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "configs/train/base.yaml")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results/cars_by_score.json")
    args = parser.parse_args(argv)
    if len(set(args.cars)) != len(args.cars):
        parser.error("--cars lists a number twice")
    if max(args.cars) > MAX_CARS:
        parser.error(f"--cars: at most {MAX_CARS}")
    config = load_train_config(args.config)
    if config.stages[0] == SCENARIO_STAGE:
        parser.error(
            f"--config: stage {SCENARIO_STAGE} cannot be scored, its scenarios are not drawn "
            f"from seed {EVAL_SEED}"
        )
    default_cars = config.ppo.n_envs
    if default_cars not in args.cars:
        parser.error(f"--cars must include the config's default, {default_cars}")
    return args


def main(argv: list[str] | None = None) -> int:
    """Runs every car count, writes the results file and returns the exit code."""
    args = parse_args(argv)
    config = load_train_config(args.config)
    report: dict[str, Any] = {
        "note": NOTE,
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_sha": git_sha(),
        "config": recorded_path(args.config),
        "ppo": settings(config),
        "minutes": args.minutes,
        "eval": {
            "simulator": config.simulator,
            "stage": config.stages[0],
            "mode": config.mode,
            "first_seed": EVAL_SEED,
            "episodes": args.episodes,
        },
        "machine": machine_details(),
        "default_cars": config.ppo.n_envs,
        "chosen_cars": None,
    }
    runs: dict[int, list[dict[str, Any]]] = {cars: [] for cars in args.cars}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    # Repeats outside, car counts inside: slow drift of the machine hits every count.
    for repeat in range(args.repeats):
        for cars in args.cars:
            run = run_in_fresh_process(
                train_and_score,
                args.config,
                cars,
                config.seed + repeat,
                args.minutes,
                args.episodes,
            )
            runs[cars].append(run)
            report["results"] = [summarize(count, done) for count, done in runs.items() if done]
            args.out.write_text(json.dumps(report, indent=2) + "\n")
            print(
                f"repeat {repeat + 1}/{args.repeats}, {cars} cars: {run['steps']} steps, "
                f"success {run['eval']['success_rate']:.1%}",
                flush=True,
            )
    rows = {row["cars"]: row for row in report["results"]}
    default = rows.pop(config.ppo.n_envs)
    report["chosen_cars"] = chosen_count(default, list(rows.values()))
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(table(report["results"]))
    print(f"chosen cars: {report['chosen_cars']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

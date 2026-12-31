"""Runs one training experiment and adds its record to the trial log.

    python -m ninelives.run_trial --baseline --minutes 2
    python -m ninelives.run_trial --set ppo.learning_rate=1.0e-4 --minutes 2 --margin 1

The config is a file that names every value or a setup made of parts
(docs/training-setup.md). The one change is applied to what was read from it; no file is
changed. It may not be a world setting. The changed settings train
for `--minutes`, the policy of the last update finished in time is scored on every stage on
the search seeds, and keep_rule.py compares it with the best kept record of the unchanged
config. `--baseline` trains the unchanged config and logs it as kept, to be that first best.
"""

import argparse
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from ninelives.compare_cars import (
    EVAL_EPISODES,
    EVAL_SEED,
    positive_number,
    train_for_minutes,
)
from ninelives.eval import evaluate
from ninelives.keep_rule import Scores, Verdict, keep_or_revert
from ninelives.measure_speed import at_least
from ninelives.mujoco_batch import mujoco_provenance
from ninelives.provenance import provenance
from ninelives.saved_settings import saved_text, settings_hash, start_record
from ninelives.setup_loader import Setup, effective_values, load_setup
from ninelives.sim_config import REPO_ROOT, load_sim_config
from ninelives.train_config import TrainConfig
from ninelives.trial_log import (
    TrialRecord,
    append_record,
    read_records,
    survives_json,
)

BASELINE_CHANGE = "baseline: no change"
TRIAL_SETTINGS_DIR = "trial_settings"
# A score under another of these says nothing about whether the change is better.
FIXED_SETTINGS = ("seed", "mode", "stages", "simulator")


def check_change(original: Setup, changed: Setup) -> None:
    """Raises ValueError if the change does nothing or makes the scores incomparable."""
    before, after = original.config, changed.config
    if after == before:
        raise ValueError("--set changes nothing: check the setting's name and value")
    for name in FIXED_SETTINGS:
        if getattr(after, name) != getattr(before, name):
            raise ValueError(f"--set cannot change {name}: the scores would not be comparable")
    old, new = effective_values(original), effective_values(changed)
    world = [
        name
        for name, (setting, value) in new.items()
        if setting.world and (name not in old or old[name][1] != value)
    ]
    if world:
        raise ValueError(
            f"--set cannot change {', '.join(world)}: a world setting changes what an eval "
            "episode is, so the scores would not be comparable"
        )


def check_scorable(config: TrainConfig) -> None:
    """Raises ValueError for a policy `evaluate` cannot score as it was trained."""
    if config.residual is not None:
        raise ValueError("residual configs cannot be scored: eval has no residual control")
    if config.ppo.activation != "tanh":
        raise ValueError("only tanh policies can be scored: export supports no other")


def record_config(setup: Setup, minutes: float, episodes: int) -> dict[str, Any]:
    """The record's `config`: everything that must match for two scores to be compared,
    apart from the seeds."""
    config = setup.config
    sim_config = load_sim_config(config.mode, config.stages[0], inputs=config.inputs)
    hashes = provenance(sim_config, None)
    settings = {
        "train": setup.raw,
        "settings_hash": settings_hash(config),
        "minutes": minutes,
        "episodes": episodes,
        "controller": config.controller,
        "physics_hash": hashes["physics_hash"],
        "controller_config_hash": hashes["controller_config_hash"],
        # The hashes above cover the Rapier car only.
        **(mujoco_provenance(config.inputs.urdf) if config.simulator == "mujoco" else {}),
    }
    if not survives_json(settings):
        raise ValueError("the changed config holds a value the log cannot store")
    return settings


def check_appendable(path: Path) -> None:
    """Raises OSError if a record could not be added to `path`, so that no training run is
    lost to it. Creates the log's folder, not the log."""
    if path.exists():
        with path.open("ab"):
            return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=path.parent):
        return


def save_trial_settings(log_path: Path, config: TrainConfig) -> None:
    """Keeps the trial's full settings beside the log, once per hash."""
    path = log_path.parent / TRIAL_SETTINGS_DIR / f"{settings_hash(config)}.yaml"
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    partial.write_text(saved_text(config, start_record(config)))
    partial.replace(path)


def read_log(path: Path) -> list[TrialRecord]:
    """The log's good records, none if there is no file yet; broken lines are reported."""
    try:
        log = read_records(path)
    except FileNotFoundError:
        return []
    if log.broken:
        print(f"warning: {path}: skipped {len(log.broken)} broken lines", file=sys.stderr)
    return log.records


def best_scores(
    records: list[TrialRecord], settings: dict[str, Any], seeds: dict[str, int]
) -> Scores | None:
    """The scores of the latest kept record that ran with `settings` and `seeds`."""
    for record in reversed(records):
        if record.decision == "kept" and record.config == settings and record.seeds == seeds:
            return record.scores
    return None


def train_and_score_stages(config: TrainConfig, minutes: float, episodes: int) -> Scores:
    """Trains `config` and scores the policy on every stage, on the search seeds."""
    policy_json = train_for_minutes(config, minutes)["policy_json"]
    return {
        f"{stage}_{config.mode}": evaluate(
            config.controller,
            stage,
            config.mode,
            episodes,
            EVAL_SEED,
            policy_json=policy_json,
            simulator=config.simulator,
            inputs=config.inputs,
        )["summary"]
        for stage in config.stages
    }


def run_trial(args: argparse.Namespace) -> tuple[TrialRecord, str]:
    """Runs the trial the arguments describe; returns its record and the decision's reason.
    Raises ValueError or OSError before training if the trial cannot be run, RuntimeError
    if training or scoring fails, and OSError if the record cannot be written after all."""
    started_utc = datetime.now(UTC).isoformat(timespec="seconds")
    started = time.monotonic()
    if args.set is not None and len(args.set) > 1:
        raise ValueError("--set may be given once: a trial tries one change")
    original = load_setup(args.config)
    records = read_log(args.log)
    seeds = {"train": original.config.seed, "eval_first_seed": EVAL_SEED}

    if args.baseline:
        setup, best = original, None
    else:
        setup = load_setup(args.config, args.set)
        check_change(original, setup)
        unchanged = record_config(original, args.minutes, args.episodes)
        best = best_scores(records, unchanged, seeds)
        if best is None:
            raise ValueError(
                f"{args.log} has no kept score of the unchanged config to beat: run "
                "--baseline with the same --config, --log, --minutes and --episodes first"
            )
    config = setup.config
    check_scorable(config)
    check_appendable(args.log)
    settings = record_config(setup, args.minutes, args.episodes)
    save_trial_settings(args.log, config)

    scores = train_and_score_stages(config, args.minutes, args.episodes)
    if best is None:
        verdict = Verdict("kept", "baseline: the score later changes have to beat")
    else:
        verdict = keep_or_revert(best, scores, args.margin)
    record = TrialRecord(
        change=BASELINE_CHANGE if args.baseline else args.set[0],
        config=settings,
        seeds=seeds,
        started_utc=started_utc,
        wall_seconds=round(time.monotonic() - started, 1),
        scores=scores,
        decision=verdict.decision,
    )
    append_record(args.log, record)
    return record, verdict.reason


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """The command line (`argv`, or the real one when None)."""
    parser = argparse.ArgumentParser(description="Run one training experiment and log it.")
    change = parser.add_mutually_exclusive_group(required=True)
    change.add_argument(
        "--set", action="append", metavar="PART.KEY=VALUE", help="the one setting to change"
    )
    change.add_argument(
        "--baseline", action="store_true", help="train the unchanged config, as the first best"
    )
    parser.add_argument(
        "--minutes", type=positive_number, required=True, help="training time of the trial"
    )
    parser.add_argument(
        "--margin", type=positive_number, help="points the mean success rate must gain"
    )
    parser.add_argument(
        "--episodes", type=at_least(1), default=EVAL_EPISODES, help="eval episodes per stage"
    )
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "configs/train/base.yaml")
    parser.add_argument("--log", type=Path, default=REPO_ROOT / "results/trials.jsonl")
    args = parser.parse_args(argv)
    if args.baseline and args.margin is not None:
        parser.error("--margin does not apply to --baseline")
    if not args.baseline and args.margin is None:
        parser.error("--set needs --margin")
    return args


def main(argv: list[str] | None = None) -> int:
    """Runs one trial, prints the decision and returns the exit code."""
    args = parse_args(argv)
    try:
        record, reason = run_trial(args)
    except (OSError, RuntimeError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"trial not logged: {error}") from error
    rates = [summary["success_rate"] for summary in record.scores.values()]
    print(f"{record.decision}: {reason}")
    print(f"mean success {sum(rates) / len(rates):.1%}, logged to {args.log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

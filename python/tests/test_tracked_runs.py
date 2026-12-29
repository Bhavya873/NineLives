"""The configs of docs/plans/tracked-runs.md: one change each, trackable, unseen test seeds
and a time that fits the night."""

import dataclasses
import json
import re

import pytest

from ninelives.mlflow_store import load_mlflow_module
from ninelives.sim_config import REPO_ROOT
from ninelives.train_config import load_train_config

run_tracking = load_mlflow_module("run_tracking")

CONFIG_DIR = REPO_ROOT / "configs" / "train"
PLAN = (REPO_ROOT / "docs" / "plans" / "tracked-runs.md").read_text()
NAMES = sorted(path.stem for path in CONFIG_DIR.glob("tracked-*.yaml"))
BASE = "tracked-base"
FIRST_TEST_SEED = 5_000_000
NIGHT_MINUTES = 270
EVAL_MINUTES = 25
# Export, evals and registration after a run, which --max-minutes does not cover.
AFTER_RUN_MINUTES = 1


def config(name):
    return load_train_config(CONFIG_DIR / f"{name}.yaml")


def settings(name):
    return run_tracking.flattened(dataclasses.asdict(config(name)))


def run_cap_minutes():
    # Every mention must agree, so the training command cannot drift from the prose.
    caps = set(re.findall(r"--max-minutes (\d+)", PLAN))
    assert len(caps) == 1, f"the plan names these caps: {sorted(caps)}"
    return int(caps.pop())


def test_there_are_at_least_six_runs_and_the_plan_runs_each():
    assert len(NAMES) >= 6
    loops = re.findall(r"^for run in (.+); do$", PLAN, re.MULTILINE)
    assert loops
    assert all(sorted(loop.split()) == NAMES for loop in loops)


@pytest.mark.parametrize("name", NAMES)
def test_every_run_can_be_tracked(name):
    run_tracking.check_can_track(config(name))


@pytest.mark.parametrize("name", [name for name in NAMES if name != BASE])
def test_each_run_differs_from_the_baseline_in_one_setting(name):
    base, changed = settings(BASE), settings(name)
    assert changed.keys() == base.keys()
    assert len([key for key in base if base[key] != changed[key]]) == 1


def test_no_two_runs_are_the_same():
    every = [json.dumps(settings(name), sort_keys=True) for name in NAMES]
    assert len(set(every)) == len(every)


def test_the_plan_scores_every_policy_on_the_test_block():
    seeds = re.findall(r"score \S+ (\d+) runs/tracked-eval/final/", PLAN)
    assert seeds
    assert {int(seed) for seed in seeds} == {FIRST_TEST_SEED}


@pytest.mark.parametrize("name", NAMES)
def test_the_seeds_a_run_is_scored_on_stay_below_the_test_block(name):
    run = config(name)
    checkpoints = run.total_steps // run.checkpoint_every_steps
    # The best-checkpoint block, then one promotion block per checkpoint after it.
    past_last_seed = run.eval_seed + (checkpoints + 2) * run.eval_episodes
    assert past_last_seed <= FIRST_TEST_SEED


@pytest.mark.parametrize("name", NAMES)
def test_a_run_ends_within_its_cap_at_the_measured_speed(name):
    report = json.loads((REPO_ROOT / "results" / "tracked_runs_speed.json").read_text())
    speed = report["results"][0]["steps_per_second"]
    assert config(name).total_steps / speed / 60 < run_cap_minutes()


def test_the_night_fits_even_if_every_run_hits_its_cap():
    training = len(NAMES) * (run_cap_minutes() + AFTER_RUN_MINUTES)
    assert training + EVAL_MINUTES <= NIGHT_MINUTES

"""The car count comparison: the time budget, the rule, its arguments and one tiny run."""

import json
from types import SimpleNamespace

import pytest
import yaml

from ninelives import compare_cars
from ninelives.sim_config import REPO_ROOT


def row(cars, success, spread=0.125):
    return {"cars": cars, "success_rate": success, "spread": spread}


DEFAULT = row(64, 0.5)


def test_a_clear_gain_replaces_the_default():
    assert compare_cars.chosen_count(DEFAULT, [row(512, 0.75)]) == 512


def test_the_highest_passing_median_wins():
    others = [row(512, 0.75), row(4096, 0.875)]
    assert compare_cars.chosen_count(DEFAULT, others) == 4096


@pytest.mark.parametrize(
    ("default", "other"),
    [
        (DEFAULT, row(512, 0.625)),  # gain equal to the spread
        (row(64, 0.5, spread=0.1), row(512, 0.6, spread=0.0)),  # equal, despite float error
        (row(64, 0.5, spread=0.5), row(512, 0.75)),  # within the default's spread
        (DEFAULT, row(512, 0.75, spread=0.5)),  # within its own spread
        (DEFAULT, row(512, 0.25)),
    ],
)
def test_the_default_stays_without_a_clear_gain(default, other):
    assert compare_cars.chosen_count(default, [other]) == 64


def test_a_summary_has_the_median_score_and_the_spread():
    runs = [{"eval": {"success_rate": rate}} for rate in (0.5, 0.25, 0.375)]
    result = compare_cars.summarize(512, runs)
    assert (result["success_rate"], result["spread"]) == (0.375, 0.25)


@pytest.fixture
def budget(monkeypatch):
    """A 10 s budget on a clock the test sets, with a stand-in model."""
    monkeypatch.setattr(compare_cars, "checkpoint_policy_json", lambda model, _: model.weights)
    now = [100.0]
    state = SimpleNamespace(curriculum=SimpleNamespace(unlocked_stages=lambda: ["A"]))
    callback = compare_cars.TimeBudgetCallback(10.0, state, clock=lambda: now[0])
    callback.model = SimpleNamespace(weights="untrained", get_vec_normalize_env=lambda: None)
    callback._on_training_start()

    def at(seconds, weights):
        now[0] = 100.0 + seconds
        callback.model.weights = weights

    return callback, at


def test_the_last_update_finished_in_time_is_kept(budget):
    callback, at = budget
    callback._on_rollout_start()
    at(4.0, "first")
    callback.num_timesteps = 100
    callback._on_rollout_start()
    assert callback._on_step()
    at(11.0, "late")
    callback.num_timesteps = 200
    callback._on_rollout_start()
    assert not callback._on_step()

    assert callback.result() == {
        "policy_json": "first",
        "steps": 100,
        "updates": 1,
        "seconds": 4.0,
        "unlocked_stages": ["A"],
    }


def test_a_run_with_no_finished_update_is_an_error(budget):
    callback, at = budget
    callback._on_rollout_start()
    at(10.0, "untrained")
    assert not callback._on_step()
    with pytest.raises(RuntimeError, match="raise --minutes"):
        callback.result()


def test_training_that_ends_early_is_an_error(budget):
    callback, at = budget
    callback._on_rollout_start()
    at(4.0, "first")
    callback._on_rollout_start()
    assert callback._on_step()
    with pytest.raises(RuntimeError, match="before the time was up"):
        callback.result()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--cars", "0", "64", "--minutes", "1"], "must be at least 1"),
        (["--cars", "64", "64", "--minutes", "1"], "lists a number twice"),
        (["--cars", "64", "4097", "--minutes", "1"], "at most 4096"),
        (["--cars", "512", "--minutes", "1"], "must include the config's default, 64"),
        (["--cars", "64", "--minutes", "0"], "above 0"),
        (["--cars", "64", "--minutes", "inf"], "above 0"),
        (["--cars", "64", "--minutes", "nan"], "above 0"),
        (["--cars", "64", "--minutes", "soon"], "not a number"),
        (["--cars", "64", "--minutes", "1", "--repeats", "2"], "must be at least 3"),
    ],
)
def test_bad_arguments_are_refused(args, message, capsys):
    with pytest.raises(SystemExit):
        compare_cars.parse_args(args)
    assert message in capsys.readouterr().err


def test_a_scenario_stage_config_is_refused_before_training(tmp_path, capsys):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw.update(stages=["G"], simulator="mujoco")
    raw["curriculum"]["stage_weights"] = {"G": 1.0}
    raw["checkpoint"]["eval_seed"] = 20_000_000
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(raw))

    with pytest.raises(SystemExit):
        compare_cars.parse_args(["--cars", "64", "--minutes", "1", "--config", str(config)])

    assert "stage G cannot be scored" in capsys.readouterr().err


@pytest.mark.parametrize("simulator", ["rapier", "mujoco"])
def test_a_run_is_scored_on_the_configs_simulator(tmp_path, monkeypatch, simulator):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw.update(stages=["A"], randomize=False, simulator=simulator)
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(raw))
    scored = []

    def fake_evaluate(*_, **options):
        scored.append(options["simulator"])
        return {"summary": {"success_rate": 0.5}}

    monkeypatch.setattr(compare_cars, "train_for_minutes", lambda *_: {"policy_json": "{}"})
    monkeypatch.setattr(compare_cars, "evaluate", fake_evaluate)

    compare_cars.train_and_score(config, cars=2, seed=0, minutes=1.0, episodes=1)

    assert scored == [simulator]


def test_a_tiny_real_run_scores_three_seeds_and_writes_the_file(tmp_path):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw["stages"] = ["A"]
    raw["ppo"].update(n_envs=2, n_steps=16, batch_size=16, n_epochs=1)
    raw["checkpoint"]["eval_episodes"] = 2
    config = tmp_path / "tiny.yaml"
    config.write_text(yaml.safe_dump(raw))
    out = tmp_path / "cars.json"

    args = ["--cars", "2", "4", "--minutes", "0.05", "--episodes", "4"]
    assert compare_cars.main([*args, "--config", str(config), "--out", str(out)]) == 0

    report = json.loads(out.read_text())
    assert report["default_cars"] == 2
    assert report["chosen_cars"] in (2, 4)
    assert [result["cars"] for result in report["results"]] == [2, 4]
    for result in report["results"]:
        assert [run["seed"] for run in result["runs"]] == [0, 1, 2]
        for run in result["runs"]:
            assert run["steps"] == run["updates"] * result["cars"] * 16
            assert 0 < run["seconds"] <= 3.0
            assert run["unlocked_stages"] == ["A"]
            assert 0.0 <= run["eval"]["success_rate"] <= 1.0

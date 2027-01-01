"""One experiment: what a change may be, which score it must beat, and tiny real runs."""

import pytest
import yaml

from ninelives import run_trial
from ninelives.setup_loader import changed_settings
from ninelives.sim_config import REPO_ROOT
from ninelives.trial_log import TrialRecord, read_records

BASE = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())


def tiny_config(tmp_path, **top_level):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw["stages"] = ["A", "B"]
    raw["ppo"].update(n_envs=2, n_steps=16, batch_size=16, n_epochs=1)
    raw["checkpoint"]["eval_episodes"] = 2
    raw.update(top_level)
    path = tmp_path / "tiny.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


def command(tmp_path, config, *args):
    log = tmp_path / "trials.jsonl"
    common = ["--minutes", "0.05", "--episodes", "4"]
    return [*args, *common, "--config", str(config), "--log", str(log)]


@pytest.fixture
def no_training(monkeypatch):
    """Fails the test if a refused trial reaches training."""

    def train(*_):
        raise AssertionError("training started")

    monkeypatch.setattr(run_trial, "train_for_minutes", train)


@pytest.fixture
def fake_scores(monkeypatch):
    """Stands in for training and scoring; returns the configs that were trained."""
    trained = []

    def score(config, *_):
        trained.append(config)
        return {"A_realistic": {"success_rate": 0.5}}

    monkeypatch.setattr(run_trial, "train_and_score_stages", score)
    return trained


def test_a_change_applies_to_a_copy():
    changed = changed_settings(BASE, "curriculum.unlock.beat_pd=false")
    assert changed["curriculum"]["unlock"]["beat_pd"] is False
    assert BASE["curriculum"]["unlock"]["beat_pd"] is True


@pytest.mark.parametrize(
    ("assignment", "message"),
    [
        ("ppo.learning_rate", "needs section.key=value"),
        ("=1", "needs section.key=value"),
        ("ppo..n_steps=1", "needs section.key=value"),
        ("ppo.n_steps=", "needs section.key=value"),
        ("ppo.net_arch=[1,", "not valid YAML"),
        ("seed.value=1", "seed is not a section"),
        ("residual.scale=1", "residual is not a section"),
    ],
)
def test_a_malformed_change_is_refused(assignment, message):
    with pytest.raises(ValueError, match=message):
        changed_settings(BASE, assignment)


@pytest.mark.parametrize(
    ("assignment", "message"),
    [
        (
            "ppo.learning_rat=1.0e-4",
            "unknown setting ppo.learning_rat; did you mean ppo.learning_rate",
        ),
        ("learning_rate=1.0e-4", "unknown setting learning_rate; did you mean ppo.learning_rate"),
        ("ppo.learning_rate=3.0e-4", "changes nothing"),
        ("seed=5", "cannot change seed"),
        ("mode=arcade", "cannot change mode"),
        ("stages=[A]", "cannot change stages"),
        ("simulator=mujoco", "cannot change simulator"),
        ("ppo.activation=relu", "only tanh"),
        ("ppo.learning_rate=.nan", "cannot store"),
        ("ppo.n_envs=0", "at least 1"),
        ("ppo.batch_size=1", "at least 2"),
        ("ppo.n_steps=0", "at least 2"),
        ("curriculum=1", "missing or invalid setting"),
        ("ppo.gamma=0.9", "run --baseline"),
    ],
)
def test_a_trial_that_cannot_be_compared_is_refused_before_training(
    tmp_path, no_training, fake_scores, assignment, message
):
    # Without randomization, so only the change itself can be refused.
    config = tiny_config(tmp_path, randomize=False)
    original = config.read_bytes()
    if message != "run --baseline":
        run_trial.main(command(tmp_path, config, "--baseline"))
    log = tmp_path / "trials.jsonl"
    before = log.read_bytes() if log.exists() else None

    with pytest.raises(SystemExit, match=message):
        run_trial.main(command(tmp_path, config, "--set", assignment, "--margin", "1"))

    assert (log.read_bytes() if log.exists() else None) == before
    assert len(fake_scores) == (0 if before is None else 1)
    assert config.read_bytes() == original


@pytest.mark.parametrize(
    ("changed_rate", "margin", "decision"),
    [
        (0.52, "1", "kept"),
        (0.51, "1", "kept"),
        (0.505, "1", "reverted"),
        (0.52, "3", "reverted"),
        (0.40, "1", "reverted"),
    ],
)
def test_a_change_is_kept_only_if_it_gains_the_margin_over_the_baseline(
    tmp_path, monkeypatch, capsys, changed_rate, margin, decision
):
    def score(config, *_):
        rate = changed_rate if config.ppo.gamma == 0.9 else 0.5
        return {"A_realistic": {"success_rate": rate}}

    monkeypatch.setattr(run_trial, "train_and_score_stages", score)
    config = tiny_config(tmp_path)
    run_trial.main(command(tmp_path, config, "--baseline"))
    run_trial.main(command(tmp_path, config, "--set", "ppo.gamma=0.9", "--margin", margin))

    baseline, trial = read_records(tmp_path / "trials.jsonl").records
    assert (baseline.decision, trial.decision) == ("kept", decision)
    assert trial.scores == {"A_realistic": {"success_rate": changed_rate}}
    assert f"\n{decision}: " in capsys.readouterr().out


def test_a_residual_config_is_refused(tmp_path, no_training):
    ppo = {**BASE["ppo"], "initial_action_bias": 0.0}
    config = tiny_config(tmp_path, residual={"base": "pd", "scale": 0.5}, ppo=ppo)
    with pytest.raises(SystemExit, match="residual"):
        run_trial.main(command(tmp_path, config, "--baseline"))


def test_a_scenario_stage_config_is_refused_before_training(tmp_path, no_training):
    config = tiny_config(
        tmp_path,
        stages=["G"],
        simulator="mujoco",
        curriculum={**BASE["curriculum"], "stage_weights": {"G": 1.0}},
        checkpoint={**BASE["checkpoint"], "eval_seed": 20_000_000},
    )
    with pytest.raises(SystemExit, match="stage G configs cannot be scored"):
        run_trial.main(command(tmp_path, config, "--baseline"))


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--minutes", "1"], "one of the arguments --set --baseline is required"),
        (["--baseline", "--set", "a=1", "--minutes", "1"], "not allowed with"),
        (["--baseline", "--minutes", "1", "--margin", "1"], "does not apply"),
        (["--set", "a=1", "--minutes", "1"], "--set needs --margin"),
        (["--set", "a=1", "--minutes", "1", "--margin", "0"], "above 0"),
        (["--baseline", "--minutes", "0"], "above 0"),
        (["--baseline", "--minutes", "1", "--episodes", "0"], "at least 1"),
    ],
)
def test_bad_arguments_are_refused(args, message, capsys):
    with pytest.raises(SystemExit):
        run_trial.parse_args(args)
    assert message in capsys.readouterr().err


def record(rate, decision="kept", settings=None, seeds=None):
    return TrialRecord(
        change="x",
        config=settings or {"minutes": 2.0},
        seeds=seeds or {"train": 0},
        started_utc="2000-01-01T00:00:00+00:00",
        wall_seconds=1.0,
        scores={"A_realistic": {"success_rate": rate}},
        decision=decision,
    )


def test_the_best_is_the_latest_kept_record_with_the_same_settings_and_seeds():
    records = [
        record(0.1),
        record(0.2),
        record(0.3, decision="reverted"),
        record(0.4, settings={"minutes": 3.0}),
        record(0.5, seeds={"train": 1}),
    ]
    best = run_trial.best_scores(records, {"minutes": 2.0}, {"train": 0})
    assert best == {"A_realistic": {"success_rate": 0.2}}
    assert run_trial.best_scores(records, {"minutes": 4.0}, {"train": 0}) is None


@pytest.mark.parametrize("option", [["--minutes", "0.1"], ["--episodes", "5"]])
def test_a_baseline_run_with_other_options_is_not_compared(tmp_path, fake_scores, option):
    config = tiny_config(tmp_path)
    run_trial.main(command(tmp_path, config, "--baseline"))
    args = command(tmp_path, config, "--set", "ppo.gamma=0.9", "--margin", "1")
    with pytest.raises(SystemExit, match="run --baseline"):
        run_trial.main([*args, *option])


def test_broken_log_lines_are_reported_and_skipped(tmp_path, fake_scores, capsys):
    (tmp_path / "trials.jsonl").write_text("not a record\n")
    config = tiny_config(tmp_path)
    run_trial.main(command(tmp_path, config, "--baseline"))
    assert "skipped 1 broken lines" in capsys.readouterr().err


def test_an_unreadable_log_stops_the_trial_before_training(tmp_path, no_training):
    (tmp_path / "trials.jsonl").mkdir()
    with pytest.raises(SystemExit, match="trial not logged"):
        run_trial.main(command(tmp_path, tiny_config(tmp_path), "--baseline"))


def test_a_read_only_log_stops_the_trial_before_training(tmp_path, no_training):
    log = tmp_path / "trials.jsonl"
    log.touch(mode=0o444)
    with pytest.raises(SystemExit, match="trial not logged.*Permission denied"):
        run_trial.main(command(tmp_path, tiny_config(tmp_path), "--baseline"))


def test_a_run_without_a_finished_update_adds_no_record(tmp_path):
    args = command(tmp_path, tiny_config(tmp_path), "--baseline")
    args[args.index("--minutes") + 1] = "0.000001"
    with pytest.raises(SystemExit, match="raise --minutes"):
        run_trial.main(args)
    assert not (tmp_path / "trials.jsonl").exists()


@pytest.mark.parametrize(
    ("controller", "simulator"), [("ai", "rapier"), ("hybrid", "rapier"), ("ai", "mujoco")]
)
def test_the_policy_is_scored_as_the_config_says(tmp_path, monkeypatch, controller, simulator):
    scored = []

    def fake_evaluate(used, stage, *_, **options):
        scored.append((used, stage, options["simulator"]))
        return {"summary": {"success_rate": 0.5}}

    monkeypatch.setattr(run_trial, "train_for_minutes", lambda *_: {"policy_json": "{}"})
    monkeypatch.setattr(run_trial, "evaluate", fake_evaluate)
    curriculum = {**BASE["curriculum"], "start_at_hardest": True}
    config = tiny_config(
        tmp_path,
        controller=controller,
        curriculum=curriculum,
        simulator=simulator,
        randomize=False,
    )
    run_trial.main(command(tmp_path, config, "--baseline"))
    assert scored == [(controller, "A", simulator), (controller, "B", simulator)]

    record = read_records(tmp_path / "trials.jsonl").records[0]
    # A MuJoCo score also depends on MuJoCo and its car model; Rapier's records are as before.
    mujoco_keys = {"simulator", "mujoco_version", "car_model_hash"} & record.config.keys()
    assert len(mujoco_keys) == (3 if simulator == "mujoco" else 0)


def test_a_tiny_real_baseline_and_change_are_logged_and_leave_the_config(tmp_path, capsys):
    config = tiny_config(tmp_path)
    original = config.read_bytes()

    assert run_trial.main(command(tmp_path, config, "--baseline")) == 0
    change = command(tmp_path, config, "--set", "ppo.learning_rate=1.0e-4", "--margin", "1")
    assert run_trial.main(change) == 0

    assert config.read_bytes() == original
    log = read_records(tmp_path / "trials.jsonl")
    assert not log.broken
    baseline, trial = log.records
    assert (baseline.change, baseline.decision) == ("baseline: no change", "kept")
    assert trial.change == "ppo.learning_rate=1.0e-4"
    assert baseline.config["train"] == yaml.safe_load(original)
    assert trial.config["train"]["ppo"]["learning_rate"] == 1.0e-4
    for entry in log.records:
        assert set(entry.scores) == {"A_realistic", "B_realistic"}
        assert entry.seeds == {"train": 0, "eval_first_seed": 1_500_000}
        assert entry.config["physics_hash"] and entry.config["controller_config_hash"]
    assert f"{trial.decision}: " in capsys.readouterr().out

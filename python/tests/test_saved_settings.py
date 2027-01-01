"""A run's saved settings: the same run again from one file, what refuses it, the trials
that keep it, and a setup's car and texts wherever its policy is scored."""

import json
import logging
import os
import shutil
import subprocess
import sys
import tomllib

import pytest
import yaml

pytest.importorskip("ninelives_mujoco")

from stable_baselines3 import PPO  # noqa: E402

from ninelives import run_trial, saved_settings, sim_config, train  # noqa: E402
from ninelives.callbacks import RunCheckpointCallback  # noqa: E402
from ninelives.eval import evaluate  # noqa: E402
from ninelives.rollout import checkpoint_policy_json, evaluate_fixed_seeds  # noqa: E402
from ninelives.saved_settings import saved_text, settings_hash, start_record  # noqa: E402
from ninelives.setup_loader import load_setup  # noqa: E402
from ninelives.sim_config import REPO_ROOT, SimInputs  # noqa: E402
from ninelives.trial_log import read_records  # noqa: E402

# Two updates of 32 steps each, on the drop alone.
TINY = {
    "stages.list": ["A"],
    "ppo.n_envs": 2,
    "ppo.n_steps": 16,
    "ppo.batch_size": 16,
    "ppo.n_epochs": 1,
    "run.total_steps": 64,
    "run.checkpoint.eval_episodes": 2,
}


def tiny_setup(tmp_path, parts=None, **values):
    path = tmp_path / "tiny.yaml"
    path.write_text(yaml.safe_dump({"parts": parts or {}, "set": {**TINY, **values}}))
    return path


def weights_of(run_dir):
    model = PPO.load(run_dir / "latest" / "model.zip", device="cpu")
    return {name: value.numpy().tobytes() for name, value in model.policy.state_dict().items()}


def train_in(runs, config, run_id, *arguments):
    train.train(["--config", str(config), "--run-id", run_id, "--runs-dir", str(runs), *arguments])
    return runs / run_id


def saved_in(run_dir):
    return yaml.safe_load((run_dir / "settings.yaml").read_text())


def replaced(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def test_a_run_from_saved_settings_is_the_same_after_its_sources_changed(tmp_path):
    """In a copy of the repo, so that base.yaml, a preset and a TOML file can be edited."""
    repo = tmp_path / "repo"
    for folder in ("python/ninelives", "configs", "assets/car"):
        ignore = shutil.ignore_patterns("__pycache__")
        shutil.copytree(REPO_ROOT / folder, repo / folder, ignore=ignore)
    module_paths = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    others = [path for path in module_paths if path != str(REPO_ROOT / "python")]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(repo / "python"), *others])}
    config = tiny_setup(tmp_path, {"controller": "legacy_allocation"})

    def run(config_path, run_id):
        command = [sys.executable, "-m", "ninelives.train", "--config", str(config_path)]
        command += ["--run-id", run_id, "--runs-dir", str(tmp_path / "runs")]
        subprocess.run(command, env=env, check=True, capture_output=True, text=True)
        return tmp_path / "runs" / run_id

    first = run(config, "first")
    preset = repo / "configs/parts/controller/legacy_allocation.yaml"
    preset.write_text("allocation:\n  lag_compensation: 0.5\n")
    replaced(repo / "configs/train/base.yaml", "gamma: 0.99", "gamma: 0.9")
    replaced(repo / "configs/scenarios.toml", "height_m = [1.5, 8.0]", "height_m = [2.0, 3.0]")
    again = run(first / "settings.yaml", "again")
    changed = run(config, "changed")

    assert saved_in(again)["hash"] == saved_in(first)["hash"]
    assert weights_of(again) == weights_of(first)
    assert saved_in(changed)["hash"] != saved_in(first)["hash"]


def test_the_saved_file_holds_the_final_settings(tmp_path):
    run_dir = train_in(
        tmp_path, tiny_setup(tmp_path), "r", "--set", "ppo.gamma=0.9", "--total-steps", "32"
    )
    saved = saved_in(run_dir)
    assert saved["train"]["ppo"]["gamma"] == 0.9
    assert saved["train"]["total_steps"] == 32
    assert saved["car"] == "current"
    assert saved["texts"]["scenarios_toml"] == SimInputs.read().scenarios_toml
    assert saved["texts"]["urdf"] == SimInputs.read().urdf
    setup = load_setup(run_dir / "settings.yaml")
    assert settings_hash(setup.config) == saved["hash"]


def test_a_file_without_parts_is_saved_and_runs_again(tmp_path):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw["stages"] = ["A"]
    raw["ppo"].update(n_envs=2, n_steps=16, batch_size=16, n_epochs=1)
    raw["total_steps"] = 32
    raw["reward_overrides"] = {"hard_landing": 0.0}
    raw["curriculum"]["unlock"]["beat_pd"] = False
    config = tmp_path / "old.yaml"
    config.write_text(yaml.safe_dump(raw))
    first = train_in(tmp_path, config, "first")
    again = train_in(tmp_path, first / "settings.yaml", "again")
    assert saved_in(again)["hash"] == saved_in(first)["hash"]
    assert weights_of(again) == weights_of(first)


def test_a_saved_file_refuses_edits_and_set(tmp_path):
    setup = load_setup(tiny_setup(tmp_path))
    path = tmp_path / "settings.yaml"
    path.write_text(saved_text(setup.config, start_record(setup.config)))
    with pytest.raises(ValueError, match="--set cannot change"):
        load_setup(path, ["ppo.gamma=0.9"])
    replaced(path, "gamma: 0.99", "gamma: 0.9")
    with pytest.raises(ValueError, match="hash does not match"):
        load_setup(path)


def test_a_saved_file_with_a_part_missing_is_refused(tmp_path):
    setup = load_setup(tiny_setup(tmp_path))
    path = tmp_path / "settings.yaml"
    path.write_text(saved_text(setup.config, start_record(setup.config)))
    replaced(path, "car: current\n", "")
    with pytest.raises(ValueError, match="not a complete saved settings file"):
        load_setup(path)


def test_a_saved_file_is_refused_once_approach_toml_differs(tmp_path, monkeypatch):
    setup = load_setup(tiny_setup(tmp_path))
    path = tmp_path / "settings.yaml"
    path.write_text(saved_text(setup.config, start_record(setup.config)))
    shutil.copytree(sim_config.CONFIGS_DIR, tmp_path / "configs")
    replaced(tmp_path / "configs/approach.toml", "max_roll_deg = 10.0", "max_roll_deg = 11.0")
    monkeypatch.setattr(saved_settings, "CONFIGS_DIR", tmp_path / "configs")
    with pytest.raises(ValueError, match="approach.toml has changed"):
        load_setup(path)


@pytest.mark.parametrize("steps", ["0", "-1"])
def test_a_total_steps_override_out_of_range_is_refused(tmp_path, steps):
    with pytest.raises(ValueError, match="run.total_steps must be at least 1"):
        train_in(tmp_path, tiny_setup(tmp_path), "no", "--total-steps", steps)
    assert not (tmp_path / "no").exists()


def test_a_restart_starts_from_the_same_checkpoint(tmp_path):
    first = train_in(tmp_path, tiny_setup(tmp_path), "first")
    checkpoint = first / "latest"
    warm = train_in(
        tmp_path, tiny_setup(tmp_path), "warm", "--init-from", str(checkpoint), "--keep-curriculum"
    )
    assert saved_in(warm)["start"]["init_from"] == str(checkpoint.resolve())
    again = train_in(tmp_path, warm / "settings.yaml", "again")
    assert saved_in(again)["start"] == saved_in(warm)["start"]
    assert weights_of(again) == weights_of(warm)

    with pytest.raises(ValueError, match="already says which checkpoint"):
        train_in(tmp_path, warm / "settings.yaml", "no", "--init-from", str(checkpoint))
    replaced_state = json.loads((checkpoint / "state.json").read_text()) | {"steps": 1}
    (checkpoint / "state.json").write_text(json.dumps(replaced_state))
    with pytest.raises(ValueError, match="has changed"):
        train_in(tmp_path, warm / "settings.yaml", "no")
    shutil.rmtree(checkpoint)
    with pytest.raises(ValueError, match="not a checkpoint folder"):
        train_in(tmp_path, warm / "settings.yaml", "no")
    assert not (tmp_path / "no").exists()


def test_a_resume_keeps_the_saved_file_and_names_what_differs(tmp_path, caplog):
    run_dir = train_in(tmp_path, tiny_setup(tmp_path), "r")
    before = (run_dir / "settings.yaml").read_bytes()
    with caplog.at_level(logging.WARNING):
        train_in(
            tmp_path,
            tiny_setup(tmp_path),
            "r",
            "--resume",
            "--set",
            "ppo.gamma=0.9",
            "--set",
            "reward.weights.tilt=0.1",
        )
    assert "these differ from what the run started with: ppo.gamma, reward_toml" in caplog.text
    assert (run_dir / "settings.yaml").read_bytes() == before


def test_a_resume_names_what_differs_after_the_first_checkpoint_changed(tmp_path, caplog):
    checkpoint = train_in(tmp_path, tiny_setup(tmp_path), "first") / "latest"
    warm = tiny_setup(tmp_path)
    train_in(tmp_path, warm, "warm", "--init-from", str(checkpoint))
    shutil.rmtree(checkpoint)
    with caplog.at_level(logging.WARNING):
        train_in(tmp_path, warm, "warm", "--resume", "--set", "ppo.gamma=0.9")
    assert "these differ from what the run started with: ppo.gamma" in caplog.text


# run_trial


@pytest.fixture
def scored(monkeypatch):
    """Stands in for training and scoring; returns the configs that were trained."""
    trained = []

    def score(config, *_):
        trained.append(config)
        return {"A_realistic": {"success_rate": 0.5}}

    monkeypatch.setattr(run_trial, "train_and_score_stages", score)
    return trained


def trial(tmp_path, config, *arguments):
    log = tmp_path / "trials.jsonl"
    common = ["--minutes", "0.05", "--episodes", "4", "--config", str(config), "--log", str(log)]
    return run_trial.main([*arguments, *common])


def test_a_trial_on_a_setup_keeps_its_full_settings(tmp_path, scored):
    config = tiny_setup(tmp_path)
    trial(tmp_path, config, "--baseline")
    trial(tmp_path, config, "--set", "reward.weights.tilt=0.1", "--margin", "1")
    baseline, changed = read_records(tmp_path / "trials.jsonl").records
    assert baseline.config["settings_hash"] != changed.config["settings_hash"]
    for record in (baseline, changed):
        path = tmp_path / "trial_settings" / f"{record.config['settings_hash']}.yaml"
        assert settings_hash(load_setup(path).config) == record.config["settings_hash"]
    assert "tilt = 0.1" in scored[-1].inputs.reward_toml


@pytest.mark.parametrize("changed_file", ["preset", "toml"])
def test_a_changed_preset_or_toml_value_needs_a_new_baseline(
    tmp_path, scored, monkeypatch, changed_file
):
    shutil.copytree(sim_config.CONFIGS_DIR, tmp_path / "configs")
    monkeypatch.setattr(sim_config, "CONFIGS_DIR", tmp_path / "configs")
    monkeypatch.setattr("ninelives.setup_loader.PARTS_DIR", tmp_path / "configs/parts")
    config = tiny_setup(tmp_path, {"ppo": "refine"})
    trial(tmp_path, config, "--baseline")
    if changed_file == "preset":
        replaced(tmp_path / "configs/parts/ppo/refine.yaml", "1.0e-4", "2.0e-4")
    else:
        replaced(
            tmp_path / "configs/scenarios.toml", "height_m = [1.5, 8.0]", "height_m = [2.0, 3.0]"
        )
    with pytest.raises(SystemExit, match="run --baseline"):
        trial(tmp_path, config, "--set", "ppo.gamma=0.9", "--margin", "1")


@pytest.mark.parametrize("kind", ["setup", "full"])
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--set", "ppo.gamma=0.9", "--set", "ppo.ent_coef=0.1"], "may be given once"),
        (["--set", "air.mode=arcade"], "cannot change mode"),
        (["--set", "ppo.gama=0.9"], "did you mean ppo.gamma"),
    ],
)
def test_a_trial_takes_one_learning_change(tmp_path, scored, kind, arguments, message):
    config = tiny_setup(tmp_path)
    if kind == "full":
        config = REPO_ROOT / "configs/train/base.yaml"
    with pytest.raises(SystemExit, match=message):
        trial(tmp_path, config, *arguments, "--margin", "1")
    assert not scored


@pytest.mark.parametrize(
    "assignment",
    ["stages.stage_a.height_m=[2.0, 3.0]", "car.name=reported", "controller.pd.kp=5"],
)
def test_a_trial_refuses_a_world_setting(tmp_path, scored, assignment):
    config = tiny_setup(tmp_path, {"random_car": "none"})
    with pytest.raises(SystemExit, match="a world setting"):
        trial(tmp_path, config, "--set", assignment, "--margin", "1")
    assert not scored


# Scored with the setup's car and texts

WORLDS = {
    "reported car": ({"car": "reported", "random_car": "none"}, {}),
    "random reported cars": ({"car": "reported"}, {}),
    "start height": ({"random_car": "none"}, {"stages.stage_a.height_m": [2.0, 3.0]}),
}


@pytest.mark.parametrize("world", WORLDS)
def test_the_pd_bar_checkpoints_and_trials_fly_the_setups_world(tmp_path, monkeypatch, world):
    parts, values = WORLDS[world]
    config = load_setup(tiny_setup(tmp_path, parts, **values)).config
    seeds = (config.eval_episodes, config.eval_seed)

    def direct(controller, inputs, **arguments):
        report = evaluate(
            controller, "A", config.mode, *seeds, simulator="mujoco", inputs=inputs, **arguments
        )
        return report["summary"]

    # PD's bar.
    bar = train.pd_baseline(config)
    assert bar["A"] == direct("pd", config.inputs)["success_rate"]
    assert direct("pd", config.inputs) != direct("pd", SimInputs.read())

    # A checkpoint's eval.
    env = train.make_vec_env(config)
    model, state = train.new_run(config, env, tmp_path / "run")
    checkpoints = RunCheckpointCallback(state, tmp_path / "run", config)
    checkpoints.model = model
    normalizer = model.get_vec_normalize_env()
    rows = checkpoints.eval_rows(normalizer, "A", 4)

    def flown(inputs):
        return evaluate_fixed_seeds(
            model, normalizer, *seeds, config.mode, "A", 4, simulator="mujoco", inputs=inputs
        )

    assert rows == flown(config.inputs)
    assert rows != flown(SimInputs.read())

    # A trial's scores.
    policy_json = checkpoint_policy_json(model, normalizer)
    monkeypatch.setattr(run_trial, "train_for_minutes", lambda *_: {"policy_json": policy_json})
    scores = run_trial.train_and_score_stages(config, 1.0, 4)

    def trial_eval(inputs):
        report = evaluate(
            "ai",
            "A",
            config.mode,
            4,
            run_trial.EVAL_SEED,
            policy_json=policy_json,
            simulator="mujoco",
            inputs=inputs,
        )
        return report["summary"]

    assert scores == {"A_realistic": trial_eval(config.inputs)}
    assert scores["A_realistic"] != trial_eval(SimInputs.read())


def test_training_steps_random_cars_of_the_reported_car(tmp_path):
    run_dir = train_in(tmp_path, tiny_setup(tmp_path, {"car": "reported"}), "r")

    assert json.loads((run_dir / "latest" / "state.json").read_text())["steps"] == 64
    saved = saved_in(run_dir)
    assert saved["car"] == "reported"
    assert saved["train"]["randomize"]
    randomization = tomllib.loads(saved["texts"]["scenarios_toml"])["randomization"]
    assert randomization["tank_capacity_kg"] == pytest.approx([150 * 250 / 260, 350 * 250 / 260])


def test_a_tracked_run_logs_the_hash_the_settings_file_and_the_setups_car(tmp_path):
    pytest.importorskip("mlflow")
    from ninelives.run_tracking import open_store

    config = tiny_setup(tmp_path, {"car": "reported", "random_car": "none"})
    run_dir = train_in(tmp_path, config, "r", "--mlflow", str(tmp_path / "store"))
    client, _ = open_store(tmp_path / "store")
    run_id = (run_dir / "mlflow_run_id").read_text().strip()
    params = client.get_run(run_id).data.params
    assert params["settings_hash"] == saved_in(run_dir)["hash"]
    assert not any(name.startswith("inputs") for name in params)
    report_path = client.download_artifacts(run_id, "eval", str(tmp_path))
    reports = list((tmp_path / "eval").glob("*.json"))
    assert report_path and reports
    assert json.loads(reports[0].read_text())["car"] == "reported"
    starts = [entry.path for entry in client.list_artifacts(run_id, "starts")]
    files = [entry.path for entry in client.list_artifacts(run_id, starts[0])]
    assert f"{starts[0]}/settings.yaml" in files

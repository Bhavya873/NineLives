"""MLflow tracking tests (SPEC §9.13): a tiny tracked run holds its settings, scores and
files, a failed one is marked failed, a resume stays in the same run, and without the flag
MLflow is not even imported. Every store is a fresh one under tmp_path."""

import json
import subprocess
import sys
from pathlib import Path

import onnxruntime
import pytest
import torch
import yaml
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException
from stable_baselines3 import PPO

from ninelives.callbacks import CurriculumCallback, TimeLimitCallback
from ninelives.run_tracking import MetricWriter, flattened
from ninelives.sim_config import CONFIGS_DIR
from ninelives.train import train

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def tiny_config(tmp_path: Path, total_steps: int, **ppo_changes: object) -> Path:
    """The base config shrunk to a rollout of 1024 steps, with a checkpoint after each."""
    config = yaml.safe_load((CONFIGS_DIR / "train" / "base.yaml").read_text())
    config["total_steps"] = total_steps
    config["ppo"].update({"n_envs": 8, "n_steps": 128, "batch_size": 256, "n_epochs": 2})
    config["ppo"].update(ppo_changes)
    config["checkpoint"].update({"every_steps": 1024, "eval_episodes": 4})
    path = tmp_path / "tiny.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


def train_args(tmp_path: Path, config: Path, *extra: str) -> list[str]:
    """The command line of the run "tiny" under tmp_path."""
    args = ["--config", str(config), "--run-id", "tiny", "--runs-dir", str(tmp_path / "runs")]
    return [*args, *extra]


def tracked(tmp_path: Path, config: Path, *extra: str) -> object:
    """Trains (or resumes) the tiny run with its MLflow store in tmp_path/store."""
    return train(train_args(tmp_path, config, "--mlflow", str(tmp_path / "store"), *extra))


def store_client(tmp_path: Path) -> MlflowClient:
    return MlflowClient(tracking_uri=f"sqlite:///{tmp_path / 'store' / 'mlflow.db'}")


def only_run(tmp_path: Path) -> object:
    """The store's one run; fails if there are more or none."""
    client = store_client(tmp_path)
    experiment = client.get_experiment_by_name("ninelives")
    runs = client.search_runs([experiment.experiment_id])
    assert len(runs) == 1
    return runs[0]


def start_folders(tmp_path: Path, run_id: str) -> list[str]:
    """The run's per-start artifact folders, oldest step first."""
    items = store_client(tmp_path).list_artifacts(run_id, "starts")
    return sorted((item.path for item in items), key=lambda path: (len(path), path))


def test_a_tiny_run_logs_its_settings_scores_and_files(tmp_path):
    state = tracked(tmp_path, tiny_config(tmp_path, 2048))

    run = only_run(tmp_path)
    assert run.info.status == "FINISHED"
    assert run.info.run_name == "tiny"
    assert run.data.tags["outcome"] == "completed"
    assert run.data.params["seed"] == "0"
    assert run.data.params["total_steps"] == "2048"
    assert run.data.params["ppo.n_envs"] == "8"
    for name in ("git_sha", "physics_hash", "controller_config_hash"):
        assert run.data.params[name]
    assert {"eval/success_rate", "curriculum/unlocked", "time/fps"} <= set(run.data.metrics)
    assert run.data.metrics["wall_seconds"] > 0
    assert (tmp_path / "runs" / "tiny" / "mlflow_run_id").read_text().strip() == run.info.run_id
    client = store_client(tmp_path)
    history = client.get_metric_history(run.info.run_id, "eval/success_rate")
    assert history[-1].step == state.steps
    [version] = client.search_model_versions(f"run_id='{run.info.run_id}'")
    assert version.tags["trained_on_play_moments"] == "false"

    files = Path(client.download_artifacts(run.info.run_id, "", str(tmp_path)))
    [first_start] = start_folders(tmp_path, run.info.run_id)
    assert first_start.startswith("starts/0-")
    assert (files / first_start / "config.yaml").is_file()
    assert (files / first_start / "configs" / "reward.toml").is_file()
    settings = json.loads((files / first_start / "settings.json").read_text())
    assert settings["git_sha"] == run.data.params["git_sha"]
    policy = json.loads((files / "policy" / "policy.json").read_text())
    assert policy["trained"]["run_id"] == "tiny"
    session = onnxruntime.InferenceSession(files / "policy" / "policy.onnx")
    assert session.get_outputs()[0].name == "actions"
    report = json.loads((files / "eval" / "eval_ai_A_realistic.json").read_text())
    assert report["summary"]["episodes"] == 4
    assert (files / "eval" / "eval_ai_A_realistic.csv").is_file()


def test_a_run_that_fails_is_marked_failed_and_keeps_its_error(tmp_path, monkeypatch):
    def fail(callback):
        raise RuntimeError("the sim broke")

    monkeypatch.setattr(CurriculumCallback, "_on_rollout_end", fail)

    with pytest.raises(RuntimeError, match="the sim broke"):
        tracked(tmp_path, tiny_config(tmp_path, 1024))

    run = only_run(tmp_path)
    assert run.info.status == "FAILED"
    assert run.data.tags["error"] == "RuntimeError: the sim broke"
    assert run.data.metrics["wall_seconds"] > 0


def test_the_scores_of_a_rollout_cut_short_after_a_checkpoint_are_logged(tmp_path, monkeypatch):
    def interrupt_after_the_checkpoint(callback):
        if callback.num_timesteps >= 1024:
            raise KeyboardInterrupt
        return True

    # Ctrl-C on the step that made the checkpoint: SB3 never dumps that rollout.
    monkeypatch.setattr(TimeLimitCallback, "_on_step", interrupt_after_the_checkpoint)

    state = tracked(tmp_path, tiny_config(tmp_path, 4096))

    run = only_run(tmp_path)
    assert run.info.status == "FINISHED"
    assert run.data.tags["outcome"] == "stopped_early"
    assert run.data.tags["exported_checkpoint"] == "best"
    history = store_client(tmp_path).get_metric_history(run.info.run_id, "eval/success_rate")
    assert [metric.step for metric in history] == [state.steps]


def test_a_run_whose_settings_cannot_be_saved_is_marked_failed(tmp_path, monkeypatch):
    def refuse(client, run_id, **kwargs):
        raise MlflowException("disk is full")

    monkeypatch.setattr(MlflowClient, "log_batch", refuse)

    with pytest.raises(MlflowException, match="disk is full"):
        tracked(tmp_path, tiny_config(tmp_path, 1024))

    assert only_run(tmp_path).info.status == "FAILED"


def test_a_hybrid_run_saves_the_hybrid_controllers_eval_report(tmp_path):
    path = tiny_config(tmp_path, 1024)
    config = yaml.safe_load(path.read_text())
    config["controller"] = "hybrid"
    config["curriculum"]["start_at_hardest"] = True
    path.write_text(yaml.safe_dump(config))

    tracked(tmp_path, path)

    reports = store_client(tmp_path).list_artifacts(only_run(tmp_path).info.run_id, "eval")
    assert "eval/eval_hybrid_A_realistic.json" in [item.path for item in reports]


def test_a_run_interrupted_before_learning_is_marked_killed(tmp_path, monkeypatch):
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("ninelives.train.new_run", interrupt)

    with pytest.raises(KeyboardInterrupt):
        tracked(tmp_path, tiny_config(tmp_path, 1024))

    assert only_run(tmp_path).info.status == "KILLED"


def test_a_resumed_run_continues_the_same_mlflow_run(tmp_path):
    tracked(tmp_path, tiny_config(tmp_path, 1024))
    first = only_run(tmp_path)

    state = tracked(tmp_path, tiny_config(tmp_path, 2048), "--resume")

    run = only_run(tmp_path)
    assert run.info.run_id == first.info.run_id
    assert run.info.status == "FINISHED"
    # Params are those of the first start; the resume's settings are saved as files.
    assert run.data.params["total_steps"] == "1024"
    assert run.data.metrics["wall_seconds"] > first.data.metrics["wall_seconds"]
    client = store_client(tmp_path)
    steps = [m.step for m in client.get_metric_history(run.info.run_id, "time/total_timesteps")]
    assert max(steps) == state.steps
    first_start, second_start = start_folders(tmp_path, run.info.run_id)
    assert first_start.startswith("starts/0-")
    assert second_start.startswith("starts/1024-")


def test_a_resume_that_dies_before_a_checkpoint_keeps_its_own_settings(tmp_path, monkeypatch):
    tracked(tmp_path, tiny_config(tmp_path, 1024))

    def fail(callback):
        raise RuntimeError("diverged")

    with monkeypatch.context() as patch:
        # The first step of the chunk, so it ends before any checkpoint.
        patch.setattr(CurriculumCallback, "_on_step", fail)
        with pytest.raises(RuntimeError, match="diverged"):
            tracked(tmp_path, tiny_config(tmp_path, 2048), "--resume")
    failed = only_run(tmp_path)
    # What the first chunk exported is no longer presented as this chunk's result.
    assert "exported_checkpoint" not in failed.data.tags

    tracked(tmp_path, tiny_config(tmp_path, 2048, learning_rate=0.0001), "--resume")

    client = store_client(tmp_path)
    folders = start_folders(tmp_path, failed.info.run_id)
    steps = [folder.split("-")[0] for folder in folders]
    assert steps == ["starts/0", "starts/1024", "starts/1024"]
    settings = [
        json.loads(
            Path(
                client.download_artifacts(
                    failed.info.run_id, f"{folder}/settings.json", str(tmp_path)
                )
            ).read_text()
        )
        for folder in folders[1:]
    ]
    assert [start["ppo"]["learning_rate"] for start in settings] == [0.0003, 0.0001]


def test_a_run_stopped_by_the_time_limit_says_so_and_a_resume_clears_it(tmp_path):
    tracked(tmp_path, tiny_config(tmp_path, 4096), "--max-minutes", "0")
    stopped = only_run(tmp_path)
    assert stopped.data.tags["outcome"] == "stopped_early"
    # No checkpoint was reached, so there is no best/ to export.
    assert stopped.data.tags["exported_checkpoint"] == "latest"

    tracked(tmp_path, tiny_config(tmp_path, 4096), "--resume")

    assert only_run(tmp_path).data.tags["outcome"] == "completed"


def test_resuming_an_untracked_run_with_the_flag_is_refused(tmp_path):
    train(train_args(tmp_path, tiny_config(tmp_path, 1024)))

    with pytest.raises(SystemExit, match="not tracked from its start"):
        tracked(tmp_path, tiny_config(tmp_path, 2048), "--resume")

    client = store_client(tmp_path)
    experiment = client.get_experiment_by_name("ninelives")
    assert client.search_runs([experiment.experiment_id]) == []


def test_resuming_against_another_store_is_refused(tmp_path):
    tracked(tmp_path, tiny_config(tmp_path, 1024))
    args = train_args(tmp_path, tiny_config(tmp_path, 2048), "--resume")

    with pytest.raises(SystemExit, match="not in this store"):
        train([*args, "--mlflow", str(tmp_path / "other")])


def test_tracking_does_not_change_what_is_learned(tmp_path):
    config = tiny_config(tmp_path, 2048)
    tracked(tmp_path, config)
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    train(train_args(plain_dir, config))

    weights = [
        torch.nn.utils.parameters_to_vector(
            PPO.load(root / "runs" / "tiny" / "latest" / "model.zip").policy.parameters()
        )
        for root in (tmp_path, plain_dir)
    ]
    assert torch.equal(*weights)


def test_without_the_flag_mlflow_is_never_imported_and_no_store_appears(tmp_path):
    args = train_args(tmp_path, tiny_config(tmp_path, 1024))
    # A None entry in sys.modules makes any `import mlflow` raise.
    script = (
        "import sys; sys.modules['mlflow'] = None\n"
        "from ninelives.train import train\n"
        f"train({args!r})\n"
        "assert sys.modules['mlflow'] is None\n"
        "assert 'ninelives.run_tracking' not in sys.modules\n"
        "assert 'ninelives.model_registry' not in sys.modules\n"
    )
    export_args = ["--run", str(tmp_path / "runs" / "tiny"), "--checkpoint", "latest"]
    export_args += ["--out", str(tmp_path / "policy.json")]
    script += (
        "from ninelives.export import main\n"
        f"main({export_args!r})\n"
        "assert 'ninelives.run_tracking' not in sys.modules\n"
        "assert 'ninelives.model_registry' not in sys.modules\n"
    )

    subprocess.run([sys.executable, "-c", script], cwd=PACKAGE_DIR, check=True)

    assert not (tmp_path / "runs" / "tiny" / "mlflow_run_id").exists()
    assert not list(tmp_path.rglob("mlflow.db"))
    assert (tmp_path / "policy.json").is_file()


def test_the_flag_without_mlflow_installed_says_what_to_install(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "mlflow", None)
    monkeypatch.delitem(sys.modules, "ninelives.run_tracking")
    monkeypatch.delattr("ninelives.run_tracking")

    with pytest.raises(SystemExit, match=r'pip install -e "python\[tracking\]"'):
        tracked(tmp_path, tiny_config(tmp_path, 1024))

    assert not (tmp_path / "runs").exists()


def test_a_config_whose_policy_cannot_be_exported_is_refused_before_training(tmp_path):
    with pytest.raises(SystemExit, match="activation: tanh"):
        tracked(tmp_path, tiny_config(tmp_path, 1024, activation="relu"))

    assert not (tmp_path / "runs").exists()


def test_a_residual_config_is_refused(tmp_path):
    path = tiny_config(tmp_path, 1024, initial_action_bias=0.0)
    config = yaml.safe_load(path.read_text())
    config["residual"] = {"base": "pd", "scale": 0.3}
    path.write_text(yaml.safe_dump(config))

    with pytest.raises(SystemExit, match="residual"):
        tracked(tmp_path, path)


def test_a_folder_that_cannot_hold_the_store_is_reported(tmp_path):
    (tmp_path / "store").write_text("a file, not a folder")

    with pytest.raises(SystemExit, match="as the MLflow folder"):
        tracked(tmp_path, tiny_config(tmp_path, 1024))


@pytest.mark.parametrize("name", ["what?", "50%20"])
def test_a_folder_name_that_would_move_the_store_is_refused(tmp_path, name):
    args = train_args(tmp_path, tiny_config(tmp_path, 1024))

    with pytest.raises(SystemExit, match="must not contain"):
        train([*args, "--mlflow", str(tmp_path / name)])

    assert not (tmp_path / "runs").exists()


def test_a_metric_write_that_fails_only_warns(caplog):
    class BrokenClient:
        def log_batch(self, run_id, metrics):
            raise MlflowException("database is locked")

    MetricWriter(BrokenClient(), "run").write({"eval/success_rate": 0.5}, {}, step=1024)

    assert "missed the metrics at step 1024" in caplog.text


def test_nested_settings_become_dotted_params():
    settings = {"ppo": {"net_arch": [64, 64]}, "mode": "realistic", "overrides": {}, "x": None}

    assert flattened(settings) == {
        "ppo.net_arch": "[64, 64]",
        "mode": "realistic",
        "overrides": "{}",
        "x": "null",
    }

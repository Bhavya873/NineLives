"""Model registration tests (SPEC §9.13): a tracked train and an export register the policy
with its hashes as tags, each version keeps its own files, and one policy is one version.
Every store is a fresh one under tmp_path."""

import json
from pathlib import Path

import pytest
from mlflow import MlflowClient
from policy_helpers import random_policy
from test_run_tracking import only_run, tiny_config, tracked

from ninelives.callbacks import RunCheckpointCallback
from ninelives.export import main as export_main
from ninelives.model_registry import MODEL_NAME
from ninelives.run_files import save_checkpoint
from ninelives_sim import text_hash


def versions(tmp_path: Path) -> list:
    """The store's registered versions, oldest first."""
    client = MlflowClient(tracking_uri=f"sqlite:///{tmp_path / 'store' / 'mlflow.db'}")
    found = client.search_model_versions(f"name='{MODEL_NAME}'")
    return sorted(found, key=lambda version: int(version.version))


def stored_policy(tmp_path: Path, version) -> str:
    """The text of the version's own policy.json, after checking where it is."""
    folder = tmp_path / "store" / "models" / version.tags["policy_hash"]
    assert version.source == folder.as_uri()
    assert (folder / "policy.onnx").is_file()
    return (folder / "policy.json").read_text()


def assert_tags_describe_the_stored_policy(tmp_path: Path, version) -> None:
    text = stored_policy(tmp_path, version)
    policy = json.loads(text)
    assert version.tags == {
        "policy_hash": text_hash([text]),
        "obs_schema_hash": policy["obs_schema_hash"],
        "git_sha": policy["trained"]["git_sha"],
        "run_id": policy["trained"]["run_id"],
        "steps": str(policy["trained"]["steps"]),
        # A run that never trained on play moments says so.
        "trained_on_play_moments": "false",
    }


def score_evals(monkeypatch: pytest.MonkeyPatch, success: float) -> None:
    """Makes every best-checkpoint eval score `success`: what a tiny run really scores
    differs between processors, and a tie keeps the earlier best/."""
    monkeypatch.setattr(RunCheckpointCallback, "evaluate", lambda *_: success)


def stored_files(tmp_path: Path, version) -> dict[str, bytes]:
    """Every file in the version's own folder, by name."""
    folder = tmp_path / "store" / "models" / version.tags["policy_hash"]
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def saved_run(tmp_path: Path) -> Path:
    """An untracked run folder with a latest/ checkpoint of a made-up policy."""
    model, normalizer = random_policy()
    run_dir = tmp_path / "made-up"
    save_checkpoint(run_dir / "latest", model, normalizer)
    # Every run folder has its copy of the config.
    (run_dir / "config.yaml").write_text("made up\n")
    return run_dir


def export_and_register(tmp_path: Path, run_dir: Path, *extra: str) -> Path:
    """Exports the run's latest/ to a temporary file and registers it; returns the file."""
    out = tmp_path / "out" / "policy.json"
    export_main(
        ["--run", str(run_dir), "--checkpoint", "latest", "--out", str(out)]
        + ["--mlflow", str(tmp_path / "store"), *extra]
    )
    return out


def test_a_tracked_train_registers_its_policy_linked_to_the_run(tmp_path):
    tracked(tmp_path, tiny_config(tmp_path, 1024))

    [version] = versions(tmp_path)
    assert version.run_id == only_run(tmp_path).info.run_id
    assert_tags_describe_the_stored_policy(tmp_path, version)


def test_a_resume_adds_a_version_and_leaves_the_first_ones_files(tmp_path, monkeypatch):
    score_evals(monkeypatch, 0.25)
    tracked(tmp_path, tiny_config(tmp_path, 1024))
    [first] = versions(tmp_path)
    assert_tags_describe_the_stored_policy(tmp_path, first)
    first_files = stored_files(tmp_path, first)

    score_evals(monkeypatch, 0.5)  # Higher, so the resumed policy becomes best/.
    tracked(tmp_path, tiny_config(tmp_path, 2048), "--resume", "--total-steps", "2048")

    _, second = versions(tmp_path)
    assert second.tags["policy_hash"] != first.tags["policy_hash"]
    assert stored_files(tmp_path, first) == first_files
    assert_tags_describe_the_stored_policy(tmp_path, second)


def test_exporting_the_same_policy_twice_registers_one_version(tmp_path):
    run_dir = saved_run(tmp_path)

    out = export_and_register(tmp_path, run_dir)
    export_and_register(tmp_path, run_dir)

    [version] = versions(tmp_path)
    assert stored_policy(tmp_path, version) == out.read_text()
    assert_tags_describe_the_stored_policy(tmp_path, version)
    assert version.run_id is None


def test_exporting_a_tracked_run_links_the_version_to_its_mlflow_run(tmp_path):
    tracked(tmp_path, tiny_config(tmp_path, 1024))
    run_dir = tmp_path / "runs" / "tiny"
    model, normalizer = random_policy()
    save_checkpoint(run_dir / "latest", model, normalizer)

    export_and_register(tmp_path, run_dir)

    _, exported = versions(tmp_path)
    assert exported.run_id == only_run(tmp_path).info.run_id


def test_another_registry_server_in_the_environment_is_ignored(tmp_path, monkeypatch):
    monkeypatch.setenv("MLFLOW_REGISTRY_URI", f"sqlite:///{tmp_path / 'elsewhere.db'}")

    export_and_register(tmp_path, saved_run(tmp_path))
    monkeypatch.undo()  # So the check below reads the store, not the variable.

    assert len(versions(tmp_path)) == 1
    assert not (tmp_path / "elsewhere.db").exists()


def test_a_run_tracked_in_another_store_is_refused_before_anything_is_written(tmp_path):
    run_dir = saved_run(tmp_path)
    (run_dir / "mlflow_run_id").write_text("0" * 32 + "\n")

    with pytest.raises(SystemExit, match="not in this store"):
        export_and_register(tmp_path, run_dir)

    assert not (tmp_path / "out").exists()


def test_a_registration_that_fails_says_the_file_was_written_but_not_registered(tmp_path):
    run_dir = saved_run(tmp_path)
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "models").write_text("a file, not a folder")

    with pytest.raises(SystemExit, match="exported but not registered"):
        export_and_register(tmp_path, run_dir)

    assert (tmp_path / "out" / "policy.json").is_file()
    assert versions(tmp_path) == []


@pytest.mark.parametrize(
    "options",
    [
        ["--mlflow"],
        ["--onnx", "p.onnx", "--mlflow"],
        ["--run", "runs/x", "--viewer-curve", "--mlflow"],
    ],
)
def test_registering_without_exporting_a_run_is_refused(options, capsys):
    with pytest.raises(SystemExit):
        export_main(options)

    assert "use it with --run" in capsys.readouterr().err

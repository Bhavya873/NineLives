"""Training a list of runs: a killed list carries on from another worktree, a changed
config, preset or list is refused by name, and one failed run does not stop the rest.
Skipped without the C++ build."""

import fcntl
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time

import pytest
import yaml

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mlflow")

from ninelives import run_list, setup_loader  # noqa: E402
from ninelives.run_files import save_checkpoint  # noqa: E402
from ninelives.sim_config import REPO_ROOT  # noqa: E402

# Updates of 32 steps each, on the drop alone.
TINY = {
    "stages.list": ["A"],
    "ppo.n_envs": 2,
    "ppo.n_steps": 16,
    "ppo.batch_size": 16,
    "ppo.n_epochs": 1,
    "run.total_steps": 64,
    "run.checkpoint.every_steps": 64,
    "run.checkpoint.eval_episodes": 2,
}
# Every car faults as it reaches the plate, so a run of it always fails.
KICKING_PLATE = {
    "stages.list": ["F"],
    "stages.weights.F": 1.0,
    "obstacles.stage_f.strength": [1e12, 1e12],
    "obstacles.widening.stage_f.strength": [1e12, 1e12],
    "run.total_steps": 100_000,
}
# Too short to start any run: only the manifest is made.
NO_TIME = "1e-9"


def write_setup(path, parts=None, **values):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"parts": parts or {}, "set": {**TINY, **values}}))
    return path


def write_list(path, *runs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"runs": list(runs)}))
    return path


def run(list_file, runs_dir, minutes="5"):
    arguments = ["--list", str(list_file), "--max-minutes", minutes]
    return run_list.main([*arguments, "--runs-dir", str(runs_dir)])


def manifest_of(runs_dir, name="night"):
    return json.loads((runs_dir / "lists" / name / "manifest.json").read_text())


def states(runs_dir):
    return {entry["id"]: entry["state"] for entry in manifest_of(runs_dir)["runs"]}


def steps_of(run_dir):
    return json.loads((run_dir / "latest" / "state.json").read_text())["steps"]


def snapshot(folder):
    return {
        str(path.relative_to(folder)): (
            hashlib.sha256(path.read_bytes()).hexdigest(),
            path.stat().st_mtime_ns,
        )
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def two_worktrees(tmp_path):
    """A repo of its own with the package and configs, a list, and a second worktree."""
    main, other = tmp_path / "main", tmp_path / "other"
    ignore = shutil.ignore_patterns("__pycache__")
    for folder in ("python/ninelives", "configs", "assets/car"):
        shutil.copytree(REPO_ROOT / folder, main / folder, ignore=ignore)
    (main / ".gitignore").write_text("runs/\nmlruns/\n__pycache__/\n")
    write_setup(main / "configs" / "tiny.yaml")
    longer = ["run.total_steps=4096", "run.checkpoint.every_steps=1024"]
    long_run = {"id": "second", "config": "configs/tiny.yaml", "set": longer}
    write_list(
        main / "configs" / "night.yaml",
        {"id": "first", "config": "configs/tiny.yaml"},
        long_run,
        {"id": "third", "config": "configs/tiny.yaml"},
    )
    git = ["git", "-c", "user.name=test", "-c", "user.email=test@localhost"]
    for command in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "repo"]):
        subprocess.run([*git, *command], cwd=main, check=True)
    subprocess.run([*git, "worktree", "add", "-q", str(other)], cwd=main, check=True)
    return main, other


def list_command(worktree):
    """The command and environment of `run_list` as run in `worktree`."""
    paths = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    others = [path for path in paths if path != str(REPO_ROOT / "python")]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(worktree / "python"), *others])}
    command = [sys.executable, "-m", "ninelives.run_list", "--list", "configs/night.yaml"]
    return {"args": [*command, "--max-minutes", "10"], "cwd": worktree, "env": env}


def test_a_killed_list_is_finished_from_another_worktree(tmp_path):
    main, other = two_worktrees(tmp_path)
    runs = main / "runs"
    with (tmp_path / "first.log").open("w") as log:
        command = list_command(main)
        process = subprocess.Popen(command.pop("args"), stdout=log, stderr=log, **command)
        try:
            deadline = time.monotonic() + 180
            while not (runs / "second" / "latest" / "state.json").is_file():
                assert process.poll() is None, (tmp_path / "first.log").read_text()
                assert time.monotonic() < deadline, "run 2 saved no checkpoint"
                time.sleep(0.01)
        finally:
            process.send_signal(signal.SIGKILL)
            process.wait()
    assert states(runs) == {"first": "finished", "second": "running", "third": "pending"}
    first = snapshot(runs / "first")

    command = list_command(other)
    result = subprocess.run(command.pop("args"), capture_output=True, text=True, **command)

    assert result.returncode == 0, result.stderr
    assert states(runs) == {"first": "finished", "second": "finished", "third": "finished"}
    assert steps_of(runs / "second") >= 4096
    assert snapshot(runs / "first") == first
    assert len(manifest_of(runs)["runs"][1]["starts"]) == 2
    assert (main / "mlruns" / "mlflow.db").is_file()
    assert not (other / "runs").exists() and not (other / "mlruns").exists()


@pytest.fixture
def listed(tmp_path, monkeypatch):
    """A list of two runs that use a preset of their own, with its manifest written."""
    parts = tmp_path / "parts"
    shutil.copytree(setup_loader.PARTS_DIR, parts)
    monkeypatch.setattr(setup_loader, "PARTS_DIR", parts)
    preset = parts / "ppo" / "mine.yaml"
    preset.write_text("gamma: 0.98\n")
    config = write_setup(tmp_path / "tiny.yaml", {"ppo": "mine"})
    entries = [{"id": "a", "config": str(config)}, {"id": "b", "config": str(config)}]
    list_file = write_list(tmp_path / "night.yaml", *entries)
    runs = tmp_path / "runs"
    assert run(list_file, runs, NO_TIME) == 0
    assert states(runs) == {"a": "pending", "b": "pending"}
    return {"list": list_file, "runs": runs, "config": config, "preset": preset, "entries": entries}


def refusal(listed):
    with pytest.raises(SystemExit) as refused:
        run(listed["list"], listed["runs"])
    assert not (listed["runs"] / "a").exists(), "a refused list trained"
    return str(refused.value)


def test_a_changed_config_is_refused_with_the_setting_and_values(listed):
    write_setup(listed["config"], {"ppo": "mine"}, **{"ppo.learning_rate": 0.001})

    message = refusal(listed)

    assert "run a: ppo.learning_rate: 0.0003 -> 0.001" in message
    assert "run b: ppo.learning_rate: 0.0003 -> 0.001" in message


def test_a_changed_preset_is_refused_by_its_name(listed):
    listed["preset"].write_text("gamma: 0.97\n")

    assert "run a: ppo.gamma: 0.98 -> 0.97 (preset ppo/mine)" in refusal(listed)


@pytest.mark.parametrize(
    ("change", "named"),
    [
        (lambda entries: entries[:1], "the runs were ['a', 'b'], now ['a']"),
        (lambda entries: entries[::-1], "the runs were ['a', 'b'], now ['b', 'a']"),
        (
            lambda entries: [entries[0], {**entries[1], "set": ["run.seed=5"]}],
            "run b: set [] -> ['run.seed=5']",
        ),
    ],
)
def test_a_changed_list_is_refused_with_what_changed(listed, change, named):
    write_list(listed["list"], *change(listed["entries"]))

    assert named in refusal(listed)


def test_two_commands_cannot_train_one_list(listed):
    with (listed["runs"] / "lists" / "night" / "lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)

        assert "another run_list is training night" in refusal(listed)


@pytest.mark.parametrize(
    ("runs", "message"),
    [
        ([], "lists no runs"),
        ([{"id": "a"}], "a run has `id`, `config`"),
        ([{"id": "../a", "config": "TINY"}], "not a plain folder name"),
        ([{"id": "lists", "config": "TINY"}], "not a plain folder name"),
        ([{"id": "a.partial", "config": "TINY"}], "not a plain folder name"),
        ([{"id": "a", "config": "TINY"}, {"id": "A", "config": "TINY"}], "a run id twice"),
        ([{"id": "a", "config": "TINY", "set": "ppo.gamma=0.9"}], "set must be a list"),
        ([{"id": "a", "config": "TINY", "set": ["ppo.gama=0.9"]}], "unknown setting"),
        ([{"id": "a", "config": "configs/train/base.yaml"}], "trains on MuJoCo only"),
        ([{"id": "a", "config": "missing.yaml"}], "missing.yaml"),
        ([{"id": "taken", "config": "TINY"}], "already has taken"),
    ],
)
def test_a_list_that_cannot_be_trained_is_refused_before_anything_runs(tmp_path, runs, message):
    tiny = str(write_setup(tmp_path / "tiny.yaml"))
    runs = [{**item, "config": tiny} if item.get("config") == "TINY" else item for item in runs]
    (tmp_path / "runs" / "taken").mkdir(parents=True)

    with pytest.raises(SystemExit, match=message):
        run(write_list(tmp_path / "night.yaml", *runs), tmp_path / "runs")

    assert not (tmp_path / "runs" / "lists" / "night" / "manifest.json").exists()


def test_a_failed_run_is_marked_the_next_one_trains_and_a_retry_repeats_only_it(tmp_path, capsys):
    good = str(write_setup(tmp_path / "tiny.yaml"))
    bad = str(write_setup(tmp_path / "bad.yaml", **KICKING_PLATE))
    list_file = write_list(
        tmp_path / "night.yaml", {"id": "bad", "config": bad}, {"id": "good", "config": good}
    )
    runs = tmp_path / "runs"

    assert run(list_file, runs) == 1

    assert states(runs) == {"bad": "failed", "good": "finished"}
    assert "max_fault_share" in manifest_of(runs)["runs"][0]["error"]
    assert "bad: failed" in capsys.readouterr().out
    finished = snapshot(runs / "good")

    # The failed run saved no checkpoint, so it starts over in the same folder.
    assert not (runs / "bad" / "latest").exists()
    assert run(list_file, runs) == 1
    assert [len(entry["starts"]) for entry in manifest_of(runs)["runs"]] == [2, 1]
    assert "max_fault_share" in manifest_of(runs)["runs"][0]["error"]
    assert snapshot(runs / "good") == finished


def test_a_run_that_fails_after_a_checkpoint_reports_the_steps_it_saved(listed, monkeypatch):
    real = run_list.train

    def train_then_fail(argv):
        real(argv)
        raise RuntimeError("the disk was unplugged")

    monkeypatch.setattr(run_list, "train", train_then_fail)

    assert run(listed["list"], listed["runs"]) == 1

    first = manifest_of(listed["runs"])["runs"][0]
    assert first["state"] == "failed"
    assert first["steps"] == steps_of(listed["runs"] / "a") > 0


def test_a_run_folder_made_by_something_else_is_left_alone(listed):
    (listed["runs"] / "a").mkdir()

    assert run(listed["list"], listed["runs"]) == 1

    assert states(listed["runs"]) == {"a": "pending", "b": "finished"}
    assert not list((listed["runs"] / "a").iterdir())


def test_the_time_limit_stops_the_list_and_the_next_start_carries_on(tmp_path):
    endless = str(write_setup(tmp_path / "long.yaml", **{"run.total_steps": 10_000_000}))
    list_file = write_list(
        tmp_path / "night.yaml", {"id": "a", "config": endless}, {"id": "b", "config": endless}
    )
    runs = tmp_path / "runs"

    assert run(list_file, runs, "0.02") == 0
    assert states(runs) == {"a": "stopped", "b": "pending"}
    saved = steps_of(runs / "a")

    assert run(list_file, runs, "0.02") == 0
    assert states(runs) == {"a": "stopped", "b": "pending"}
    assert steps_of(runs / "a") > saved


def test_a_run_killed_after_its_last_checkpoint_is_closed_without_more_training(tmp_path):
    config = str(write_setup(tmp_path / "tiny.yaml"))
    list_file = write_list(tmp_path / "night.yaml", {"id": "a", "config": config})
    runs = tmp_path / "runs"
    assert run(list_file, runs) == 0
    trained = steps_of(runs / "a")
    manifest_file = runs / "lists" / "night" / "manifest.json"
    manifest_file.write_text(manifest_file.read_text().replace('"finished"', '"running"'))
    # As if the kill also fell between the two renames of a save, of either checkpoint.
    for name in ("latest", "best"):
        (runs / "a" / name).rename(runs / "a" / f"{name}.old")

    assert run(list_file, runs) == 0

    assert states(runs) == {"a": "finished"}
    assert steps_of(runs / "a") == trained
    assert (runs / "a" / "best").is_dir()


def test_a_save_that_fails_halfway_leaves_the_checkpoint_as_it_was(tmp_path):
    class Model:
        def save(self, path):
            path.write_text("new")

    class Normalizer:
        def save(self, path):
            raise OSError("no space left on device")

    folder = tmp_path / "latest"
    folder.mkdir()
    (folder / "model.zip").write_text("old")

    with pytest.raises(OSError, match="no space left"):
        save_checkpoint(folder, Model(), Normalizer())

    assert (folder / "model.zip").read_text() == "old"

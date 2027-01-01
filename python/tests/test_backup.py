"""Backing up runs and the MLflow store: a restored run matches its checksums and trains
on, a damaged copy is found, nothing is overwritten, and nothing is copied without a
folder that is safe to use."""

import errno
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ninelives import backup, safe_files
from ninelives.sim_config import CONFIGS_DIR


@pytest.fixture
def repo(tmp_path):
    """A `runs/` with one file and an `mlruns/` with a small store, and a folder to back
    up to."""
    runs, mlruns, drive = tmp_path / "repo" / "runs", tmp_path / "repo" / "mlruns", tmp_path / "usb"
    (runs / "a").mkdir(parents=True)
    (runs / "a" / "state.json").write_text('{"steps": 64}')
    mlruns.mkdir()
    store = sqlite3.connect(mlruns / "mlflow.db")
    store.execute("CREATE TABLE metrics (value INTEGER)")
    store.execute("INSERT INTO metrics VALUES (7)")
    store.commit()
    store.close()
    drive.mkdir()
    return SimpleNamespace(runs=runs, mlruns=mlruns, drive=drive, root=tmp_path / "repo")


def set_folder(runs: Path, folder: object) -> None:
    (runs / "backup.toml").write_text(f'folder = "{folder}"\n')


def command(repo, *arguments) -> int:
    return backup.main(["--runs-dir", str(repo.runs), *arguments])


def save(repo) -> Path:
    set_folder(repo.runs, repo.drive)
    before = set(repo.drive.iterdir())
    assert command(repo, "save") == 0
    (made,) = set(repo.drive.iterdir()) - before
    return made


def sums(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
    }


def lose_the_disk(repo) -> None:
    shutil.rmtree(repo.runs)
    shutil.rmtree(repo.mlruns)


def test_a_backup_restores_with_the_same_checksums(repo):
    original = sums(repo.root)
    made = save(repo)

    listed = backup.read_sums(made)
    assert set(listed) == {"runs/a/state.json", "mlruns/mlflow.db", "backup.json"}
    assert {name: digest for name, digest in sums(made).items() if name != "SHA256SUMS"} == listed
    assert (repo.runs / "a" / "state.json").is_file(), "a source file was removed"
    lose_the_disk(repo)

    assert backup.main(["restore", str(made)]) == 0

    restored = sums(repo.root)
    assert restored == {name: listed[name] for name in restored}
    assert restored["runs/a/state.json"] == original["runs/a/state.json"]
    store = sqlite3.connect(repo.mlruns / "mlflow.db")
    assert store.execute("SELECT value FROM metrics").fetchall() == [(7,)]
    store.close()


def test_runs_that_mlflow_never_tracked_are_saved_and_restored(repo, tmp_path, caplog):
    shutil.rmtree(repo.mlruns)
    original = sums(repo.runs)
    with caplog.at_level(logging.INFO):
        made = save(repo)

    assert f"there is no {repo.mlruns}" in caplog.text
    assert set(backup.read_sums(made)) == {"runs/a/state.json", "backup.json"}
    shutil.rmtree(repo.runs)

    assert backup.main(["restore", str(made)]) == 0
    assert backup.main(["restore", str(made), "--to", str(tmp_path / "elsewhere")]) == 0

    # The backup also holds no settings file, which named the folder.
    assert sums(repo.runs) == {"a/state.json": original["a/state.json"]}
    assert sums(tmp_path / "elsewhere" / "runs") == sums(repo.runs)
    assert not repo.mlruns.exists()
    assert "only works at" not in caplog.text


def refuse_full_sync(monkeypatch) -> list[bool]:
    """A drive without F_FULLFSYNC, as an exFAT one; returns whether each fsync that
    follows was of a folder."""

    def refuse(descriptor, command):
        raise OSError(errno.ENOTSUP, os.strerror(errno.ENOTSUP))

    folders = []
    real_fsync = os.fsync

    def record(descriptor):
        folders.append(stat.S_ISDIR(os.fstat(descriptor).st_mode))
        real_fsync(descriptor)

    monkeypatch.setattr(safe_files, "fcntl", SimpleNamespace(F_FULLFSYNC=51, fcntl=refuse))
    monkeypatch.setattr(os, "fsync", record)
    return folders


def test_a_drive_without_a_full_sync_is_saved_to_with_fsync(repo, monkeypatch):
    folders = refuse_full_sync(monkeypatch)

    made = save(repo)

    assert not backup.damaged_files(made)
    assert set(folders) == {False, True}, "files and folders both need an fsync"


def test_a_failed_fsync_fails_the_backup_and_names_the_file(repo, monkeypatch):
    refuse_full_sync(monkeypatch)

    def fail(descriptor):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr(os, "fsync", fail)
    set_folder(repo.runs, repo.drive)

    with pytest.raises(SystemExit, match=r"Input/output error: '.*\.partial/runs/a/state\.json'"):
        command(repo, "save")

    assert not list(repo.drive.iterdir())


def test_a_second_backup_keeps_the_first(repo):
    first = save(repo)
    kept = sums(first)
    (repo.runs / "a" / "state.json").write_text('{"steps": 128}')

    assert save(repo) != first
    assert sums(first) == kept


@pytest.mark.parametrize("name", ["runs/a/state.json", "mlruns/mlflow.db", "backup.json"])
def test_a_damaged_copy_is_found_and_nothing_is_restored(repo, name):
    made = save(repo)
    content = bytearray((made / name).read_bytes())
    content[-1] ^= 1
    (made / name).write_bytes(content)
    lose_the_disk(repo)

    with pytest.raises(SystemExit, match=f"damaged, so nothing was restored: {name}"):
        backup.main(["restore", str(made)])

    assert not repo.runs.exists() and not repo.mlruns.exists()


def test_a_backup_that_lost_its_checksums_is_refused(repo):
    made = save(repo)
    (made / "SHA256SUMS").write_text("0" * 64 + "  ../outside\n")

    with pytest.raises(SystemExit, match="SHA256SUMS is damaged"):
        backup.main(["restore", str(made)])
    (made / "SHA256SUMS").unlink()
    with pytest.raises(SystemExit, match="not a finished backup"):
        backup.main(["restore", str(made)])


def test_restoring_never_overwrites_a_changed_file(repo):
    made = save(repo)
    lose_the_disk(repo)
    (repo.runs / "a").mkdir(parents=True)
    (repo.runs / "a" / "state.json").write_text("newer")

    with pytest.raises(SystemExit, match="never overwrites.*state.json"):
        backup.main(["restore", str(made)])

    assert (repo.runs / "a" / "state.json").read_text() == "newer"
    assert not (repo.mlruns / "mlflow.db").exists(), "the rest was copied anyway"


def test_restoring_refuses_a_left_over_sqlite_log(repo):
    made = save(repo)
    (repo.mlruns / "mlflow.db").unlink()
    (repo.mlruns / "mlflow.db-wal").write_text("old")

    with pytest.raises(SystemExit, match="mlflow.db-wal"):
        backup.main(["restore", str(made)])


def test_restoring_elsewhere_warns_that_the_store_has_moved(repo, tmp_path, caplog):
    made = save(repo)
    elsewhere = tmp_path / "elsewhere"

    assert backup.main(["restore", str(made), "--to", str(elsewhere)]) == 0

    assert (elsewhere / "runs" / "a" / "state.json").is_file()
    assert (elsewhere / "mlruns" / "mlflow.db").is_file()
    assert f"only works at {repo.mlruns}" in caplog.text


def test_a_file_that_changes_during_the_copy_fails_the_backup(repo, monkeypatch):
    real = backup.copy_bytes

    def copy_while_training(source, target):
        (repo.runs / "a" / "state.json").write_text('{"steps": 99999}')
        return real(source, target)

    monkeypatch.setattr(backup, "copy_bytes", copy_while_training)
    set_folder(repo.runs, repo.drive)

    with pytest.raises(SystemExit, match="stop training"):
        command(repo, "save")

    assert not list(repo.drive.iterdir())


def test_a_link_in_the_runs_is_refused(repo, tmp_path):
    (repo.runs / "linked").symlink_to(tmp_path)
    set_folder(repo.runs, repo.drive)

    with pytest.raises(SystemExit, match="linked is a link"):
        command(repo, "save")


def test_a_folder_on_the_same_disk_is_warned_about(repo, caplog):
    with caplog.at_level(logging.WARNING):
        save(repo)

    assert "on the same disk" in caplog.text


def test_without_a_folder_nothing_is_copied_and_the_message_says_how_to_set_one(repo):
    with pytest.raises(SystemExit) as refused:
        command(repo, "save")

    message = str(refused.value)
    assert "no backup folder is set, so nothing was copied" in message
    assert f"{repo.runs / 'backup.toml'}: folder = " in message
    assert not list(repo.drive.iterdir())


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("folder = ", "is not TOML"),
        ('drive = "/x"', "must name one thing"),
        ('folder = ""', "must name one thing"),
        ('folder = "backups"', "must be a full path"),
        ('folder = "/Volumes/no-such-drive/backups"', "is not a folder"),
    ],
)
def test_a_wrong_setting_is_refused(repo, text, message):
    (repo.runs / "backup.toml").write_text(text)

    with pytest.raises(SystemExit, match=message):
        command(repo, "save")


def test_a_folder_inside_what_is_backed_up_is_refused(repo):
    set_folder(repo.runs, repo.runs / "a")

    with pytest.raises(SystemExit, match="is what is being backed up"):
        command(repo, "save")


@pytest.mark.parametrize(
    "synced",
    [
        "Library/Mobile Documents/com~apple~CloudDocs",
        "Library/CloudStorage/Drive",
        "Desktop",
        "Documents/backups",
    ],
)
@pytest.mark.parametrize("through_a_link", [False, True])
def test_icloud_and_cloud_folders_are_refused(repo, tmp_path, monkeypatch, synced, through_a_link):
    home = tmp_path / "home"
    folder = home / synced
    folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    if through_a_link:
        (tmp_path / "innocent").symlink_to(folder)
        folder = tmp_path / "innocent"
    set_folder(repo.runs, folder)

    with pytest.raises(SystemExit, match="iCloud"):
        command(repo, "save")

    assert not list(folder.iterdir())


MAC_MOUNTS = """/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)
//someone@server/share on {folder} (smbfs, nodev, nosuid, mounted by someone)
"""
LINUX_MOUNTS = """/dev/sda1 on / type ext4 (rw,relatime)
server:/export on {folder} type nfs4 (rw,relatime)
"""


@pytest.mark.parametrize(("system", "text"), [("Darwin", MAC_MOUNTS), ("Linux", LINUX_MOUNTS)])
def test_a_network_folder_is_refused(repo, monkeypatch, system, text):
    listing = text.format(folder=repo.drive.resolve())
    monkeypatch.setattr(backup.platform, "system", lambda: system)
    monkeypatch.setattr(
        backup.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, stdout=listing),
    )
    set_folder(repo.runs, repo.drive)

    with pytest.raises(SystemExit, match="is on a network drive"):
        command(repo, "save")

    assert not list(repo.drive.iterdir())


def test_a_restored_run_trains_on(tmp_path):
    pytest.importorskip("ninelives_mujoco")
    pytest.importorskip("mlflow")
    from ninelives.train import train

    runs, mlruns, drive = tmp_path / "repo" / "runs", tmp_path / "repo" / "mlruns", tmp_path / "usb"
    drive.mkdir()
    config = yaml.safe_load((CONFIGS_DIR / "train" / "base.yaml").read_text())
    config.update({"total_steps": 64, "stages": ["A"], "simulator": "mujoco"})
    config["ppo"].update({"n_envs": 2, "n_steps": 16, "batch_size": 16, "n_epochs": 1})
    config["checkpoint"].update({"every_steps": 64, "eval_episodes": 2})
    path = tmp_path / "tiny.yaml"
    path.write_text(yaml.safe_dump(config))
    arguments = ["--config", str(path), "--run-id", "run", "--runs-dir", str(runs)]
    arguments += ["--mlflow", str(mlruns)]
    assert train(arguments).steps < 128
    repo = SimpleNamespace(runs=runs, mlruns=mlruns, drive=drive, root=tmp_path / "repo")
    original = sums(runs)
    made = save(repo)
    lose_the_disk(repo)

    assert backup.main(["restore", str(made)]) == 0

    assert sums(runs) == original
    artifacts = sums(made / "mlruns")
    assert sums(mlruns) == artifacts
    # A new process, as after a real restore: this one still holds the deleted database open.
    resume = [sys.executable, "-m", "ninelives.train", *arguments, "--resume"]
    subprocess.run([*resume, "--total-steps", "128"], check=True)
    assert json.loads((runs / "run" / "latest" / "state.json").read_text())["steps"] >= 128

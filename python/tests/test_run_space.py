"""The space command and the storage settings (docs/run-analysis.md): nothing is deleted
unless named, and a kept run is never offered."""

import argparse
import json
import subprocess
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ninelives import eval as eval_module
from ninelives.run_space import delete, keep, main, removable, report, unkeep
from ninelives.run_storage import RunStorage, load_storage, shared_runs_folder

FIRST, SECOND = "recordings/a/seed_1.mcap", "recordings/a/seed_2.mcap"
OTHER = "recordings/b/seed_1.mcap"


def put(root: Path, name: str, size: int = 10) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def put_batch(root: Path, batch: str, *recordings: str) -> None:
    """A batch whose `runs` table names `recordings` and one run that has none."""
    put(root, f"tables/samples/{batch}.parquet")
    path = root / "tables" / "runs" / f"{batch}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"mcap_path": [*recordings, None]}), path)


@pytest.fixture
def storage(tmp_path) -> RunStorage:
    """Two recording folders, a batch over each, and a training run beside them."""
    root = tmp_path.resolve()
    for name in (FIRST, SECOND, OTHER, "my-training-run/latest/model.zip"):
        put(root, name)
    put_batch(root, "aaaa", FIRST, SECOND)
    put_batch(root, "bbbb", OTHER)
    return RunStorage(root, limit_bytes=100)


def every_file(storage: RunStorage) -> list[str]:
    return sorted(
        path.relative_to(storage.root).as_posix()
        for path in storage.root.rglob("*")
        if path.is_file()
    )


EVERYTHING = ["recordings/a", "recordings/b", "tables/aaaa", "tables/bbbb"]


def test_the_report_deletes_nothing_and_shows_the_limit(storage):
    before = every_file(storage)

    main(["--root", str(storage.root)])
    text = report(storage)

    assert every_file(storage) == before
    assert "of 0.000 GB, OVER by" in text
    assert sorted(removable(storage)) == EVERYTHING
    assert "model.zip" not in text and "my-training-run" not in text


def test_a_kept_run_is_never_offered_and_holds_its_batch(storage):
    keep(storage, [FIRST])

    assert sorted(removable(storage)) == [SECOND, "recordings/b", "tables/bbbb"]
    for name in (FIRST, "recordings/a", "tables/aaaa"):
        with pytest.raises(ValueError, match="will not delete"):
            delete(storage, [name])
    assert len(every_file(storage)) == 9  # eight files and keep.json


@pytest.mark.parametrize(
    ("mark", "offered"),
    [
        ("recordings/a", ["recordings/b", "tables/bbbb"]),
        ("tables/bbbb", ["recordings/a", "tables/aaaa"]),
    ],
)
def test_a_kept_folder_or_batch_protects_its_runs(storage, mark, offered):
    keep(storage, [mark])

    assert sorted(removable(storage)) == offered


def test_a_run_no_longer_kept_is_offered_again(storage):
    keep(storage, [FIRST])
    unkeep(storage, [FIRST])

    assert sorted(removable(storage)) == EVERYTHING
    with pytest.raises(ValueError, match="not marked"):
        unkeep(storage, [FIRST])


def test_delete_removes_only_what_it_names(storage):
    deleted = delete(storage, ["tables/bbbb", SECOND, "recordings/b"])

    assert len(deleted) == 4
    assert every_file(storage) == [
        "my-training-run/latest/model.zip",
        FIRST,
        "tables/runs/aaaa.parquet",
        "tables/samples/aaaa.parquet",
    ]
    assert not (storage.recordings / "b").exists()


@pytest.mark.parametrize(
    "name",
    [
        "my-training-run/latest/model.zip",
        "recordings/a/../../my-training-run",
        "tables/runs/aaaa.parquet",
        "tables/cccc",
        "keep.json",
    ],
)
def test_one_name_that_may_not_go_stops_the_whole_delete(storage, name):
    before = every_file(storage)

    with pytest.raises(SystemExit) as exit_info:
        main(["--root", str(storage.root), "--delete", "recordings/b", name])

    assert exit_info.value.code == 2
    assert every_file(storage) == before


def test_what_a_stopped_recording_or_build_left_is_listed_as_unfinished(storage):
    put(storage.root, "recordings/c/seed_5.mcap.partial")
    put(storage.root, "tables/runs/.cccc.1234.tmp")
    put(storage.root, "tables/samples/dddd.parquet")

    items = removable(storage)

    assert "unfinished" in items["recordings/c"].note
    assert "unfinished" in items["tables/runs/.cccc.1234.tmp"].note
    assert "unfinished" in items["tables/dddd"].note
    assert items["tables/aaaa"].note == ""


def test_keeping_a_name_that_is_not_there_is_refused(storage):
    with pytest.raises(ValueError, match="there is no"):
        keep(storage, ["recordings/a/seed_9.mcap"])

    assert not (storage.root / "keep.json").exists()


@pytest.mark.parametrize("text", ["not json", "[]", json.dumps({"keep": "recordings/a"})])
def test_unreadable_keep_marks_offer_nothing(storage, text):
    (storage.root / "keep.json").write_text(text)

    with pytest.raises(ValueError, match="keep.json"):
        delete(storage, ["recordings/b"])

    assert (storage.root / OTHER).exists()


def test_an_unreadable_runs_table_offers_nothing(storage):
    put(storage.root, "tables/runs/cccc.parquet")

    with pytest.raises(ValueError, match="cannot read"):
        delete(storage, ["recordings/b"])

    assert (storage.root / OTHER).exists()


def test_an_empty_root_has_nothing_to_offer(tmp_path):
    assert "nothing could go" in report(RunStorage(tmp_path / "none", limit_bytes=1))


def settings(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "run_storage.toml"
    path.write_text(text)
    return path


def test_the_settings_name_the_root_and_the_limit(tmp_path):
    path = settings(tmp_path, f'root = "{tmp_path}/elsewhere"\nlimit_gb = 1.5')

    storage = load_storage(path)

    assert storage.recordings == tmp_path.resolve() / "elsewhere" / "recordings"
    assert storage.limit_bytes == 1_500_000_000
    assert load_storage(path, root=tmp_path / "other").root == tmp_path.resolve() / "other"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "needs limit_gb"),
        ("limit_gb = 0", "needs limit_gb"),
        ('limit_gb = "20"', "needs limit_gb"),
        ("limit_gb = 1\nroot = 3", "root must be"),
        ("limit_gb = 1\nfolder = 'x'", "unknown settings: folder"),
        ("limit_gb =", "is not TOML"),
    ],
)
def test_bad_settings_are_refused(tmp_path, text, message):
    with pytest.raises(ValueError, match=message):
        load_storage(settings(tmp_path, text))


def test_every_worktree_shares_the_main_checkouts_runs(tmp_path):
    main_checkout, worktree = tmp_path.resolve() / "main", tmp_path.resolve() / "worktree"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q", str(main_checkout)], check=True)
    for command in (
        ["commit", "--allow-empty", "--no-gpg-sign", "-qm", "first"],
        ["worktree", "add", "-q", str(worktree)],
    ):
        subprocess.run([*git, "-C", str(main_checkout), *command], check=True)

    assert shared_runs_folder(main_checkout) == main_checkout / "runs"
    assert shared_runs_folder(worktree) == main_checkout / "runs"


def test_eval_records_under_the_storage_root_by_default(tmp_path, monkeypatch):
    storage = RunStorage(tmp_path, limit_bytes=1)
    monkeypatch.setattr(eval_module, "load_storage", lambda: storage)
    args = argparse.Namespace(
        record="all",
        record_dir=None,
        baseline=None,
        controller="pd",
        stage="A",
        mode="arcade",
        dr=False,
        car="current",
        air="constant",
        boost=False,
        outside_forces=None,
        no_wind=False,
        no_shoves=False,
    )

    assert eval_module.record_request(args).directory == storage.recordings / "pd_A_arcade"
    args.dr, args.car, args.boost = True, "reported", True
    args.outside_forces, args.no_shoves = 0.5, True
    named = storage.recordings / "pd_A_arcade_dr_reported_boost_outside0.5_no_shoves"
    assert eval_module.record_request(args).directory == named
    args.air = "pressure"
    named = storage.recordings / "pd_A_arcade_dr_reported_pressure_air_boost_outside0.5_no_shoves"
    assert eval_module.record_request(args).directory == named

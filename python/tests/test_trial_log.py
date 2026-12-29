"""Experiment log tests: records survive a round trip, a broken file is reported line by line,
and appending never rewrites what is already there."""

import json
import math
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from ninelives.trial_log import TrialRecord, append_record, read_records

PACKAGE_DIR = Path(__file__).resolve().parents[1]


def example_record(**changes) -> TrialRecord:
    """A made-up record; the numbers are not results."""
    record = TrialRecord(
        change="example: lower the learning rate",
        config={"ppo": {"learning_rate": 0.0001, "net_arch": [64, 64]}, "note": "naïve\nline"},
        seeds={"train": 1, "eval_first_seed": 1_000_000},
        started_utc="2000-01-01T00:00:00+00:00",
        wall_seconds=12.5,
        scores={"A_realistic": {"success_rate": 0.5, "episodes": 2, "speed_kept_median": None}},
        decision="kept",
    )
    return replace(record, **changes)


def valid_line(**changes) -> str:
    data = {"format": 2, **vars(example_record())}
    data.update(changes)
    return json.dumps(data)


def test_records_come_back_as_written_and_in_order(tmp_path):
    path = tmp_path / "runs" / "trials.jsonl"
    first = example_record()
    second = example_record(decision="reverted", started_utc="2000-01-02T00:00:00Z")

    append_record(path, first)
    append_record(path, second)
    log = read_records(path)

    assert log.records == [first, second]
    assert log.broken == []
    assert path.read_bytes().count(b"\n") == 2


def test_a_record_keeps_the_mlflow_run_it_links_to(tmp_path):
    path = tmp_path / "trials.jsonl"

    append_record(path, example_record(mlflow_run_id="0123abcd"))

    assert read_records(path).records[0].mlflow_run_id == "0123abcd"


def test_appending_leaves_earlier_bytes_untouched(tmp_path):
    path = tmp_path / "trials.jsonl"
    append_record(path, example_record())
    before = path.read_bytes()

    append_record(path, example_record(decision="reverted"))

    assert path.read_bytes().startswith(before)


def test_a_half_written_line_is_reported_and_the_next_record_is_not_glued_to_it(tmp_path):
    path = tmp_path / "trials.jsonl"
    append_record(path, example_record())
    half = valid_line()[:40]
    with path.open("a") as file:
        file.write(half)

    append_record(path, example_record(decision="reverted"))
    log = read_records(path)

    assert [record.decision for record in log.records] == ["kept", "reverted"]
    assert [(line.line_number, line.text) for line in log.broken] == [(2, half)]
    assert "not a complete JSON line" in log.broken[0].reason


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (b"", "not a complete JSON line"),
        (b"\xff\xfe", "not a complete JSON line"),
        (b"[1, 2]", "not a JSON object"),
        (b"{}", "missing 'format'"),
        (valid_line(format=1).encode(), "format 1"),
        (valid_line(format=True).encode(), "format True"),
        (valid_line(format=2.0).encode(), "format 2.0"),
        (
            valid_line().replace('"decision"', '"decision": "reverted", "decision"').encode(),
            "repeated key 'decision'",
        ),
        (
            valid_line().replace('"train": 1', '"train": 2, "train": 1').encode(),
            "repeated key 'train'",
        ),
        (b'{"format": 2, "change": "x"}', "missing ['config'"),
        (valid_line(extra=1).encode(), "unknown ['extra']"),
        (valid_line(change=" ").encode(), "'change'"),
        (valid_line(config=[]).encode(), "'config'"),
        (valid_line(config={"x": math.nan}).encode(), "'config'"),
        (valid_line(seeds={"train": True}).encode(), "'seeds'"),
        (valid_line(started_utc="yesterday").encode(), "'started_utc'"),
        (valid_line(started_utc="2000-01-01T00:00:00").encode(), "'started_utc'"),
        (valid_line(wall_seconds=-1).encode(), "'wall_seconds'"),
        (valid_line(scores={}).encode(), "'scores'"),
        (valid_line(scores={"A": {"success_rate": "high"}}).encode(), "'success_rate'"),
        (valid_line(decision="maybe").encode(), "'decision'"),
        (valid_line(mlflow_run_id=" ").encode(), "'mlflow_run_id'"),
        (valid_line(mlflow_run_id=7).encode(), "'mlflow_run_id'"),
    ],
)
def test_a_broken_line_is_reported_with_its_number_and_reason(tmp_path, line, reason):
    path = tmp_path / "trials.jsonl"
    good = valid_line().encode()
    path.write_bytes(good + b"\n" + line + b"\n" + good + b"\n")

    log = read_records(path)

    assert len(log.records) == 2
    assert [broken.line_number for broken in log.broken] == [2]
    assert reason in log.broken[0].reason


@pytest.mark.parametrize(
    "changes",
    [
        {"decision": "maybe"},
        {"config": {1: "not a text key"}},
        {"config": {"sizes": (64, 64)}},
        {"wall_seconds": math.inf},
        {"scores": {"A": {"success_rate": math.nan}}},
    ],
)
def test_an_invalid_record_is_refused_and_nothing_is_written(tmp_path, changes):
    path = tmp_path / "trials.jsonl"

    with pytest.raises(ValueError):
        append_record(path, example_record(**changes))

    assert not path.exists()


def test_a_very_deeply_nested_config_is_refused_and_nothing_is_written(tmp_path):
    path = tmp_path / "trials.jsonl"
    nested: list = []
    for _ in range(100_000):
        nested = [nested]

    with pytest.raises(ValueError):
        append_record(path, example_record(config={"nested": nested}))

    assert not path.exists()


class ShortWriter:
    """A file whose write takes only a few bytes, and fails after `writes_before_failing`."""

    def __init__(self, file, writes_before_failing):
        self.file = file
        self.writes_left = writes_before_failing

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.file.close()

    def __getattr__(self, name):
        return getattr(self.file, name)

    def write(self, data):
        if self.writes_left == 0:
            raise OSError("the disk went away")
        self.writes_left -= 1
        return self.file.write(data[:7])


def shorten_appends(monkeypatch, writes_before_failing=math.inf):
    """Makes files opened for appending write through a ShortWriter."""
    real_open = Path.open

    def open_short(path, mode="r", *args, **kwargs):
        file = real_open(path, mode, *args, **kwargs)
        return ShortWriter(file, writes_before_failing) if mode == "a+b" else file

    monkeypatch.setattr(Path, "open", open_short)


def test_a_record_written_a_few_bytes_at_a_time_arrives_whole(tmp_path, monkeypatch):
    path = tmp_path / "trials.jsonl"
    shorten_appends(monkeypatch)

    append_record(path, example_record())

    log = read_records(path)
    assert log.records == [example_record()]
    assert log.broken == []


def test_a_write_that_fails_partway_costs_only_its_own_record(tmp_path, monkeypatch):
    path = tmp_path / "trials.jsonl"
    append_record(path, example_record())
    before = path.read_bytes()
    shorten_appends(monkeypatch, writes_before_failing=3)
    with pytest.raises(OSError):
        append_record(path, example_record(change="example: lost"))
    monkeypatch.undo()

    append_record(path, example_record(decision="reverted"))

    log = read_records(path)
    assert path.read_bytes().startswith(before)
    assert log.records == [example_record(), example_record(decision="reverted")]
    assert [(line.line_number, len(line.text)) for line in log.broken] == [(2, 3 * 7)]


def test_reading_a_missing_log_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_records(tmp_path / "none.jsonl")


def test_the_module_imports_without_torch_numpy_or_the_sim():
    code = (
        "import sys, ninelives.trial_log; "
        "print([m for m in ('torch', 'numpy', 'ninelives_sim') if m in sys.modules])"
    )

    done = subprocess.run(
        [sys.executable, "-c", code], cwd=PACKAGE_DIR, capture_output=True, text=True, check=True
    )

    assert done.stdout.strip() == "[]"

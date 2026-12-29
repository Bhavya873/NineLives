"""The log of training experiments: one JSON record per line (JSON Lines), one record per trial.

A trial is one change tried against the training: what changed, what it ran with, how it
scored and whether it was kept. Records are only ever appended. The fields are described in
docs/TRAINING.md. Standard library only, so reading the log needs no torch, numpy or sim.
"""

import json
import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# Goes up when a field is added, removed or changes meaning.
FORMAT_VERSION = 2
DECISIONS = ("kept", "reverted")


@dataclass
class TrialRecord:
    """One experiment."""

    # What was tried, in words.
    change: str
    # The settings the trial ran with.
    config: dict[str, Any]
    # Named seeds, e.g. the training seed and the first eval seed.
    seeds: dict[str, int]
    # When the trial started: ISO 8601 in UTC.
    started_utc: str
    # How long the trial took.
    wall_seconds: float
    # Cell name (e.g. "A_realistic") to the `summary` of that eval report (eval.py).
    scores: dict[str, dict[str, float | None]]
    # "kept" or "reverted".
    decision: str
    # The MLflow run that holds the trial's settings, scores and files (None: not tracked).
    mlflow_run_id: str | None = None


@dataclass
class BrokenLine:
    """A line of the log that holds no valid record."""

    # Counted from 1, as an editor shows it.
    line_number: int
    reason: str
    text: str


@dataclass
class TrialLog:
    """A log file's contents: the good records in file order, and every line that is not one."""

    records: list[TrialRecord]
    broken: list[BrokenLine]


def append_record(path: Path, record: TrialRecord) -> None:
    """Adds `record` as the last line of `path`, creating the file and its folder if needed.
    Raises ValueError, writing nothing, if the record is not valid. Earlier bytes are never
    rewritten; if a killed process left a half line, the record starts on a new line after it.
    One process may append to a log at a time."""
    check_record(record)
    # vars, not asdict: asdict copies deeply and hits the recursion limit sooner than json.
    try:
        line = json.dumps({"format": FORMAT_VERSION, **vars(record)}, allow_nan=False) + "\n"
    except RecursionError as error:
        raise ValueError("the record is nested too deeply to write") from error
    data = line.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b", buffering=0) as file:
        if file.seek(0, os.SEEK_END) > 0:
            file.seek(-1, os.SEEK_END)
            if file.read(1) != b"\n":
                data = b"\n" + data
        # An unbuffered write may take only part of the data.
        while data:
            data = data[file.write(data) :]
        os.fsync(file.fileno())


def read_records(path: Path) -> TrialLog:
    """Reads every line of `path`. A line that is not a valid record (cut off, not JSON, a
    missing field, another format version) is listed in `broken` with the reason, and the
    lines around it are still read. Raises FileNotFoundError if there is no file."""
    log = TrialLog(records=[], broken=[])
    lines = path.read_bytes().split(b"\n")
    # The newline that ends the last record is not a line of its own.
    if lines[-1] == b"":
        lines.pop()
    for line_number, line in enumerate(lines, start=1):
        try:
            log.records.append(parse_line(line))
        except (ValueError, RecursionError) as error:
            text = line.decode("utf-8", errors="replace")
            log.broken.append(BrokenLine(line_number, str(error), text))
    return log


def parse_line(line: bytes) -> TrialRecord:
    """The record on one line; raises ValueError saying what is wrong with it."""
    try:
        data = json.loads(line.decode("utf-8"), object_pairs_hook=object_without_repeats)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"not a complete JSON line: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("the line is not a JSON object")
    if "format" not in data:
        raise ValueError("missing 'format'")
    version = data.pop("format")
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(f"format {version!r}; this reader knows format {FORMAT_VERSION}")
    expected = set(TrialRecord.__dataclass_fields__)
    if set(data) != expected:
        missing = sorted(expected - set(data))
        unknown = sorted(set(data) - expected)
        raise ValueError(f"wrong fields: missing {missing}, unknown {unknown}")
    record = TrialRecord(**data)
    check_record(record)
    return record


def object_without_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object's keys and values; raises ValueError if a key comes twice, where plain
    json would keep the last one without saying."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"repeated key {key!r}")
        result[key] = value
    return result


def check_record(record: TrialRecord) -> None:
    """Raises ValueError naming the first field that is wrong."""
    if not isinstance(record.change, str) or not record.change.strip():
        raise ValueError("'change' must be a non-empty text")
    if not isinstance(record.config, dict) or not survives_json(record.config):
        raise ValueError("'config' must be an object of plain JSON values with text keys")
    check_seeds(record.seeds)
    check_started_utc(record.started_utc)
    if not is_number(record.wall_seconds) or record.wall_seconds < 0:
        raise ValueError("'wall_seconds' must be a number, 0 or more")
    check_scores(record.scores)
    if record.decision not in DECISIONS:
        raise ValueError(f"'decision' must be one of {DECISIONS}, not {record.decision!r}")
    run_id = record.mlflow_run_id
    if run_id is not None and (not isinstance(run_id, str) or not run_id.strip()):
        raise ValueError("'mlflow_run_id' must be a non-empty text or null")


def check_seeds(seeds: object) -> None:
    """At least one named whole-number seed."""
    if not isinstance(seeds, dict) or not seeds:
        raise ValueError("'seeds' must be a non-empty object")
    for name, seed in seeds.items():
        if not isinstance(name, str) or type(seed) is not int:
            raise ValueError(f"'seeds' entry {name!r} must be a text name and a whole number")


def check_started_utc(started_utc: object) -> None:
    """An ISO 8601 time with a zero UTC offset."""
    message = f"'started_utc' must be an ISO 8601 UTC time, not {started_utc!r}"
    if not isinstance(started_utc, str):
        raise ValueError(message)
    try:
        offset = datetime.fromisoformat(started_utc).utcoffset()
    except ValueError as error:
        raise ValueError(message) from error
    if offset != timedelta(0):
        raise ValueError(message)


def check_scores(scores: object) -> None:
    """At least one cell, each an eval summary: names to numbers or null."""
    if not isinstance(scores, dict) or not scores:
        raise ValueError("'scores' must be a non-empty object")
    for cell, summary in scores.items():
        if not isinstance(cell, str) or not isinstance(summary, dict) or not summary:
            raise ValueError(f"'scores' cell {cell!r} must be a non-empty summary object")
        for name, value in summary.items():
            if not isinstance(name, str) or not (value is None or is_number(value)):
                raise ValueError(f"'scores' {cell!r} {name!r} must be a number or null")


def is_number(value: object) -> bool:
    """A finite int or float; true and false do not count."""
    return type(value) in (int, float) and -math.inf < value < math.inf


def survives_json(value: object) -> bool:
    """Whether writing `value` as JSON and reading it back gives the same value."""
    try:
        return json.loads(json.dumps(value, allow_nan=False)) == value
    except (TypeError, ValueError, RecursionError):
        return False

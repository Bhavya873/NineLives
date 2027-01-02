"""Clean landings (docs/TECHNICAL.md §8): a run that succeeded and kept every limit of
configs/clean_landing.toml. The score stands beside the landing rule (SPEC §9.5) and never
changes it.

Judges a run's result row: an eval report's episode, or a row of the `runs` table.
"""

import math
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ninelives.compare import wilson_interval
from ninelives.robustness_sweep import check_keys, require
from ninelives.sim_config import CONFIGS_DIR
from ninelives_sim import physics_dt_s

CLEAN_LANDING_PATH = CONFIGS_DIR / "clean_landing.toml"
WHERE = "clean landing config"
# The config's tables and the settings of each.
TABLES = {
    "hard_landings": {"source"},
    "heading_error": {"source"},
    "spin": {"source", "proposed"},
    "settle_time": {"max_s", "proposed"},
}
# What the score reads as when a run lacks a measure it needs.
NOT_MEASURED = "not measured"
Row = Mapping[str, Any]


@dataclass(frozen=True)
class Limits:
    """The largest value of each measure that a clean landing may have."""

    hard_landing_compression: float
    heading_error_deg: float
    spin_rad_s: float
    settle_after_landing_s: float


def load_limits(path: Path = CLEAN_LANDING_PATH) -> Limits:
    """The limits, the borrowed ones read from the files the config names."""
    with path.open("rb") as file:
        tables = tomllib.load(file)
    check_keys(tables, set(TABLES), "the file", WHERE)
    for name, settings in TABLES.items():
        require(isinstance(tables[name], dict), f"{name} must be a table", WHERE)
        check_keys(tables[name], settings, f"[{name}]", WHERE)
    return Limits(
        hard_landing_compression=_borrowed(tables["hard_landings"]["source"]),
        heading_error_deg=_borrowed(tables["heading_error"]["source"]),
        spin_rad_s=_borrowed(tables["spin"]["source"]),
        settle_after_landing_s=_number(tables["settle_time"]["max_s"], "[settle_time] max_s"),
    )


def _borrowed(source: Any) -> float:  # noqa: ANN401
    """The number a `source = { file, key }` entry names."""
    require(isinstance(source, dict), f"a source must be a table, not {source!r}", WHERE)
    check_keys(source, {"file", "key"}, "a source", WHERE)
    texts = all(isinstance(part, str) for part in source.values())
    require(texts, f"a source's file and key must be text, not {source!r}", WHERE)
    name = f"{source['file']} {source['key']}"
    value: Any = tomllib.loads((CONFIGS_DIR / source["file"]).read_text())
    for part in source["key"].split("."):
        require(isinstance(value, dict) and part in value, f"{name} does not exist", WHERE)
        value = value[part]
    return _number(value, name)


def _number(value: Any, name: str) -> float:  # noqa: ANN401
    number = type(value) in (int, float) and math.isfinite(value) and value >= 0
    require(number, f"{name} must be a number of at least 0, not {value!r}", WHERE)
    return float(value)


def _over(value: float | None, limit: float) -> bool:
    """True if a measure that was taken is past `limit`."""
    return value is not None and value > limit


def _steps(time_s: float) -> int:
    # Settle times are differences of f32 clock readings, so they are compared as the
    # whole physics steps they stand for.
    return round(time_s / physics_dt_s())


def _settled_too_late(row: Row, limits: Limits) -> bool:
    settle_s = row["settle_after_landing_s"]
    return settle_s is None or _steps(settle_s) > _steps(limits.settle_after_landing_s)


# Whether a run breaks each limit, by the limit's name.
BREAKS: dict[str, Callable[[Row, Limits], bool]] = {
    "hard_landing": lambda row, _: row["hard_landings"] > 0,
    "heading_error": lambda row, limits: _over(
        row["landing_heading_error_deg"], limits.heading_error_deg
    ),
    "body_touch": lambda row, _: row["body_touched"],
    "spin": lambda row, limits: _over(row["touchdown_spin_rad_s"], limits.spin_rad_s),
    "settle_time": _settled_too_late,
}
# The row's keys that must be there to judge a run. `body_touched` and
# `settle_after_landing_s` are newer than old reports and tables, and `settle_time_s` tells
# a missing `settle_after_landing_s` from a car that never settled.
MEASURES = (
    "hard_landings",
    "landing_heading_error_deg",
    "body_touched",
    "touchdown_spin_rad_s",
    "settle_time_s",
    "settle_after_landing_s",
)


def _null_for_an_older_report(row: Row) -> bool:
    # A runs table gives a measure an older report lacks as null.
    return row["body_touched"] is None or (
        row["settle_after_landing_s"] is None and row["settle_time_s"] is not None
    )


def broken_limits(row: Row, limits: Limits) -> list[str] | None:
    """The limits a run breaks, in `BREAKS`' order; None if it lacks a measure."""
    if any(name not in row for name in MEASURES) or _null_for_an_older_report(row):
        return None
    return [name for name, breaks in BREAKS.items() if breaks(row, limits)]


def is_clean(row: Row, limits: Limits) -> bool | None:
    """Whether the run is a clean landing; None if it was not measured."""
    broken = broken_limits(row, limits)
    if broken is None:
        return None
    return bool(row["success"]) and not broken


def count_landings(rows: Sequence[Row], limits: Limits) -> dict[str, Any]:
    """Landings and clean landings as shares of all `rows`, with Wilson 95% intervals, and
    how many landings each limit rejects. One landing can break several limits."""
    landings = sum(bool(row["success"]) for row in rows)
    counts = {"runs": len(rows), "landings": _share(landings, len(rows))}
    broken = [broken_limits(row, limits) for row in rows]
    judged = [found for found in broken if found is not None]
    if len(judged) < len(rows):
        return {**counts, "clean_landings": NOT_MEASURED, "rejected_landings": NOT_MEASURED}
    of_landings = [found for row, found in zip(rows, judged, strict=True) if row["success"]]
    return {
        **counts,
        "clean_landings": _share(sum(not found for found in of_landings), len(rows)),
        "rejected_landings": {name: sum(name in found for found in of_landings) for name in BREAKS},
    }


def _share(count: int, runs: int) -> dict[str, Any]:
    interval = list(wilson_interval(count, runs)) if runs else None
    return {"count": count, "interval_95": interval}


def share_text(share: Mapping[str, Any] | str, runs: int) -> str:
    """One count of `count_landings` for a person to read."""
    if isinstance(share, str):
        return share
    text = f"{share['count']}/{runs}"
    if share["interval_95"] is not None:
        low, high = share["interval_95"]
        text += f" ({share['count'] / runs:.1%}, 95% interval {low:.1%} to {high:.1%})"
    return text


def count_text(counts: Mapping[str, Any]) -> str:
    """`count_landings`' two scores in one line."""
    runs = counts["runs"]
    return (
        f"landings {share_text(counts['landings'], runs)}, "
        f"clean landings {share_text(counts['clean_landings'], runs)}"
    )

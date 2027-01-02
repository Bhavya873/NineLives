"""Names the likely causes of a batch's failed runs by the rules of
configs/failure_rules.toml (docs/run-analysis.md).

    python -m ninelives.failure_causes <root>/tables/runs/<batch>.parquet

Reads the `runs` table `ninelives.run_tables` wrote for a recorded eval and prints, for
its failed runs, how many each rule matches and which rules each run breaks.
"""

import argparse
import json
import logging
import math
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from ninelives.robustness_sweep import check_keys, require
from ninelives.sim_config import CONFIGS_DIR

RULES_PATH = CONFIGS_DIR / "failure_rules.toml"
WHERE = "failure rules config"
UNKNOWN = "unknown"
# One row of the `runs` table.
Run = Mapping[str, Any]


@dataclass(frozen=True)
class Rule:
    """One rule: the setting it reads and a run's margin to breaking it, None where what
    it needs was not measured."""

    name: str
    setting: str
    margin: Callable[[Run, float], float | None]


def _below(limit: float, value: float | None) -> float | None:
    return None if value is None else limit - value


def _above(value: float | None, limit: float) -> float | None:
    return None if value is None else value - limit


def _worst_share(run: Run) -> float | None:
    shares = run.get("share_at_limit") or []
    return max((share for share in shares if share is not None), default=None)


# In the order a run's causes are listed.
RULES = (
    Rule(
        "wrong_heading",
        "max_error_deg",
        lambda run, limit: _below(limit, run.get("heading_error_at_landing_deg")),
    ),
    Rule(
        "out_of_air",
        "min_share",
        lambda run, limit: _above(run.get("lowest_air_share_in_flight"), limit),
    ),
    Rule("thruster_at_limit", "max_share", lambda run, limit: _below(limit, _worst_share(run))),
    Rule(
        "late_braking",
        "min_spare_m",
        lambda run, limit: _above(run.get("braking_spare_m"), limit),
    ),
    Rule(
        "hard_hit",
        "max_closing_speed_m_s",
        lambda run, limit: _below(limit, run.get("closing_speed_m_s")),
    ),
)


def load_rules(path: Path = RULES_PATH) -> dict[str, float]:
    """Each rule's limit by the rule's name; an error names what is wrong."""
    with path.open("rb") as file:
        tables = tomllib.load(file)
    check_keys(tables, {rule.name for rule in RULES}, "the file", WHERE)
    limits = {}
    for rule in RULES:
        table = tables[rule.name]
        require(isinstance(table, dict), f"{rule.name} must be a table", WHERE)
        check_keys(table, {rule.setting}, f"[{rule.name}]", WHERE)
        limit = table[rule.setting]
        number = type(limit) in (int, float) and math.isfinite(limit)
        require(number, f"[{rule.name}] {rule.setting} must be a number", WHERE)
        limits[rule.name] = float(limit)
    return limits


def margins(run: Run, limits: Mapping[str, float]) -> dict[str, float | None]:
    """The run's signed margin to breaking each rule: above 0 kept, 0 or below broken."""
    return {rule.name: rule.margin(run, limits[rule.name]) for rule in RULES}


def broken(run_margins: Mapping[str, float | None]) -> list[str]:
    """The rules a run breaks, in `RULES`' order."""
    return [name for name, margin in run_margins.items() if margin is not None and margin <= 0]


def likely_causes(runs: Sequence[Run], limits: Mapping[str, float]) -> dict[str, Any]:
    """The likely causes of the failed runs among `runs`: for each rule the failed and,
    for comparison, the successful runs it matches, and the failed runs it could not
    judge; then every failed run with all it matches, or "unknown"."""
    judged = [(run, margins(run, limits)) for run in runs]
    failed = [(run, run_margins) for run, run_margins in judged if not run["success"]]
    succeeded = [run_margins for run, run_margins in judged if run["success"]]
    failed_runs = [
        {"seed": run["seed"], "causes": broken(run_margins) or [UNKNOWN], "margins": run_margins}
        for run, run_margins in failed
    ]
    unknown = sum(run["causes"] == [UNKNOWN] for run in failed_runs)
    return {
        "runs": len(runs),
        "failures": len(failed),
        "unknown": unknown,
        "unknown_share": unknown / len(failed) if failed else None,
        "rules": {
            rule.name: {
                "matched_failures": sum(rule.name in broken(m) for _, m in failed),
                "matched_successes": sum(rule.name in broken(m) for m in succeeded),
                "not_measured_failures": sum(m[rule.name] is None for _, m in failed),
            }
            for rule in RULES
        },
        "failed_runs": failed_runs,
    }


def read_rows(path: Path) -> list[dict[str, Any]]:
    """The rows of one batch's `runs` table."""
    try:
        runs = pq.read_table(path).to_pylist()
    except pa.ArrowException as error:
        raise ValueError(f"{path} is not a Parquet table: {error}") from error
    if not runs or "success" not in runs[0]:
        raise ValueError(f"{path} is not a `runs` table")
    return runs


def read_runs(path: Path) -> list[dict[str, Any]]:
    """The rows of one batch's `runs` table, refusing a batch that was not recorded."""
    runs = read_rows(path)
    if all(run.get("mcap_path") is None for run in runs):
        raise ValueError(f"{path} has no recorded runs to measure")
    return runs


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Name the likely causes of failed runs.")
    parser.add_argument("runs", type=Path, help="a batch's `runs` Parquet file")
    parser.add_argument("--rules", type=Path, default=RULES_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        causes = likely_causes(read_runs(args.runs), load_rules(args.rules))
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(causes, indent=2))


if __name__ == "__main__":
    main()

"""Applies an idea's checks to its eval batches, decides, and picks the recordings to watch
(docs/ideas.md). Every score comes from `ninelives.compare_policies`.
"""

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ninelives.compare_policies import compare_policies
from ninelives.failure_causes import UNKNOWN
from ninelives.idea_record import Check, Plan
from ninelives.keep_rule import in_points

PASSED, FAILED, UNCLEAR = "passed", "failed", "unclear"
# The changed runs watched: this many of each kind, filled up from the others.
MOST_WATCHED_RUNS = 5
WATCHED_PER_CHANGE = 2
WATCHED_UNKNOWN = 1
FEWEST_RECORDINGS = 3

# Arm name to its `runs` tables, in training-seed order.
Tables = Mapping[str, Sequence[Path]]
ChangedRun = dict[str, Any]


def chosen_tables(plan: Plan, check: Check, tables: Tables, arm: str) -> list[Path]:
    """The tables of `arm` that `check` judges."""
    trained = plan.arms[arm]
    if not trained:
        return list(tables[arm])
    return [tables[arm][trained.index(seed)] for seed in plan.training_seeds(check, arm)]


def compared(
    check: Check, baseline: Sequence[Path], candidate: Sequence[Path]
) -> tuple[dict[str, Any], dict[str, Any], int]:
    """The compare command's report of the two: `check.arm`'s result, the baseline's
    summary and the number of runs judged."""
    report = compare_policies(baseline, {check.arm: candidate}, check.group)
    # As the command writes it, so a record holds exactly its numbers.
    report = json.loads(json.dumps(report))
    return report["candidates"][check.arm], report["baseline"], report["runs"]


def changed(check: Check, result: Mapping[str, Any]) -> list[ChangedRun]:
    """The runs one comparison fixed and broke, each with one recording per side (None if
    that side recorded none of them)."""

    def first(recordings: Sequence[str | None]) -> str | None:
        return next((path for path in recordings if path is not None), None)

    return [
        {
            "seed": run["seed"],
            "change": change,
            "causes": run["causes"],
            "arm": check.arm,
            "arm_recording": first(run["candidate_recordings"]),
            "against": check.against,
            "against_recording": first(run["baseline_recordings"]),
        }
        for change in ("fixed", "broken")
        for run in result[change]["runs"]
    ]


def judge_gap(interval: Sequence[float] | None, verdict: str, limit: float) -> str:
    """`limit` is in points; `interval` and `verdict` are compare's."""
    if interval is None:
        return UNCLEAR
    low, high = (in_points(end) for end in interval)
    if low >= limit and (limit < 0 or verdict == "better"):
        return PASSED
    return FAILED if high < limit else UNCLEAR


def judge_broken(lost_percents: Sequence[float | None], limit: float) -> str:
    """One share per training seed, None where the baseline landed nothing."""
    if any(lost is not None and lost > limit for lost in lost_percents):
        return FAILED
    return UNCLEAR if None in lost_percents else PASSED


def gap_check(plan: Plan, check: Check, tables: Tables) -> tuple[dict[str, Any], list[ChangedRun]]:
    result, baseline, runs = compared(
        check,
        chosen_tables(plan, check, tables, check.against),
        chosen_tables(plan, check, tables, check.arm),
    )
    numbers = {
        "name": check.name,
        "outcome": judge_gap(result["interval_95"], result["verdict"], check.limit),
        **{key: result[key] for key in ("test", "gap", "interval_95", "p", "verdict", "reason")},
        "success_rate": result["success_rate"],
        "against_success_rate": baseline["success_rate"],
        "runs": runs,
        "fixed": result["fixed"]["count"],
        "broken": result["broken"]["count"],
    }
    return numbers, changed(check, result)


def broken_check(
    plan: Plan, check: Check, tables: Tables
) -> tuple[dict[str, Any], list[ChangedRun]]:
    """Compares one training seed at a time: over several, compare counts only the runs
    that all of them broke."""
    baseline_tables = chosen_tables(plan, check, tables, check.against)
    seeds = plan.training_seeds(check, check.arm) or [None]
    comparisons = [
        compared(check, baseline_tables, [table])
        for table in chosen_tables(plan, check, tables, check.arm)
    ]
    per_seed, watched = [], []
    for seed, (result, baseline, _) in zip(seeds, comparisons, strict=True):
        landed = baseline["batches"][0]["successes"]
        lost = result["broken"]["count"]
        per_seed.append(
            {
                "training_seed": seed,
                "broken": lost,
                "landed": landed,
                "lost_percent": 100 * lost / landed if landed else None,
            }
        )
        watched += changed(check, result)
    outcome = judge_broken([row["lost_percent"] for row in per_seed], check.limit)
    runs = comparisons[0][2]
    return {"name": check.name, "outcome": outcome, "runs": runs, "seeds": per_seed}, watched


CHECKS: Mapping[str, Callable[[Plan, Check, Tables], tuple[dict[str, Any], list[ChangedRun]]]] = {
    "gap": gap_check,
    "broken": broken_check,
}


def run_checks(plan: Plan, tables: Tables) -> tuple[list[dict[str, Any]], list[ChangedRun]]:
    """Each check's numbers and outcome, and every run any comparison changed."""
    results, watched = [], []
    for check in plan.checks:
        numbers, runs = CHECKS[check.measure](plan, check, tables)
        results.append(numbers)
        watched += runs
    return results, watched


def decide(outcomes: Sequence[str]) -> str:
    if FAILED in outcomes:
        return "dropped"
    return "kept" if all(outcome == PASSED for outcome in outcomes) else "unclear"


def gap_text(check: Check, result: Mapping[str, Any]) -> str:
    interval = result["interval_95"]
    spread = (
        f"no interval ({result['reason']})"
        if interval is None
        else f"95% interval {100 * interval[0]:+.1f} to {100 * interval[1]:+.1f}"
    )
    return (
        f"{check.arm} against {check.against}, gap {100 * result['gap']:+.1f} points, {spread}, "
        f"compare says {result['verdict']}; limit {check.limit:g} points"
    )


def broken_text(check: Check, result: Mapping[str, Any]) -> str:
    judged = [row for row in result["seeds"] if row["lost_percent"] is not None]
    if not judged:
        return f"{check.against} landed no run, so none could be lost"
    worst = max(judged, key=lambda row: row["lost_percent"])
    seed = "" if worst["training_seed"] is None else f" with training seed {worst['training_seed']}"
    return (
        f"{check.arm} lost {worst['broken']} of {check.against}'s {worst['landed']} landings "
        f"({worst['lost_percent']:.1f}%){seed}; limit {check.limit:g}%"
    )


def reason(checks: Sequence[Check], results: Sequence[Mapping[str, Any]]) -> str:
    """Every check's outcome and the numbers behind it, for a person to read."""
    texts = {"gap": gap_text, "broken": broken_text}
    parts = []
    for check, result in zip(checks, results, strict=True):
        group = "" if check.group is None else f" on {check.group}"
        parts.append(
            f"{check.name}{group} {result['outcome']}: {texts[check.measure](check, result)}"
        )
    return ". ".join(parts) + "."


def pick_runs(watched: Sequence[ChangedRun]) -> list[ChangedRun]:
    """Up to `MOST_WATCHED_RUNS` changed runs that both sides recorded, in seed order.
    Raises ValueError if runs changed but none was recorded on both sides."""
    usable: dict[tuple[int, str, str], ChangedRun] = {}
    for run in sorted(watched, key=lambda run: (run["seed"], run["arm"], run["against"])):
        if run["arm_recording"] is not None and run["against_recording"] is not None:
            usable.setdefault((run["seed"], run["arm"], run["against"]), run)
    if watched and not usable:
        raise ValueError(
            "runs changed, but none was recorded on both sides: fly the evals with --record all"
        )
    picked: list[ChangedRun] = []

    def take(count: int, wanted: Callable[[ChangedRun], bool]) -> None:
        found = [run for run in usable.values() if run not in picked and wanted(run)]
        picked.extend(found[:count])

    # Unexplained failures first: fewer runs qualify for that place than for the others.
    take(WATCHED_UNKNOWN, lambda run: UNKNOWN in run["causes"])
    take(WATCHED_PER_CHANGE, lambda run: run["change"] == "fixed")
    take(WATCHED_PER_CHANGE, lambda run: run["change"] == "broken")
    take(MOST_WATCHED_RUNS - len(picked), lambda run: True)
    return sorted(picked, key=lambda run: (run["seed"], run["arm"], run["against"]))


def linked_recordings(picked: Sequence[ChangedRun]) -> list[str]:
    """The recordings the picked runs name, each once."""
    return sorted({run[side] for run in picked for side in ("arm_recording", "against_recording")})


def recordings_note(watched: Sequence[ChangedRun], picked: Sequence[ChangedRun]) -> str | None:
    """Why there are fewer than `FEWEST_RECORDINGS` to watch, or None."""
    count = len(linked_recordings(picked))
    if count >= FEWEST_RECORDINGS:
        return None
    if not watched:
        return "No run changed between the arms, so there is nothing to watch."
    return f"Only {count} recordings: too few runs changed with both sides recorded."

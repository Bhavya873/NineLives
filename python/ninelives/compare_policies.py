"""Compares candidate policies with a baseline on the same seeds: the runs each one fixed and
broke, their likely causes and recordings, and whether the gap in success is more than luck
(docs/run-analysis.md). Beside them it gives each batch's landings and clean landings
(`ninelives.clean_landing`) and the gap in clean landings, which does not change the verdict.

    python -m ninelives.compare_policies --baseline <root>/tables/runs/<batch>.parquet... \\
        --candidate <name> <runs.parquet>... [--candidate <name> <runs.parquet>...] \\
        [--group preset=<name> | spin_axis=<name> | "strength>=<x>"] [--out <report.json>]

An arm is the baseline or one candidate: one `runs` table per training seed, or one alone
for a fixed controller such as PD. Every batch of a comparison must have flown the same
seeds with the same car, physics, scenarios and MuJoCo version.
"""

import argparse
import json
import logging
import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from statistics import fmean, stdev, variance
from typing import Any

from scipy import stats

from ninelives import fingerprint
from ninelives.clean_landing import (
    NOT_MEASURED,
    Limits,
    count_landings,
    count_text,
    is_clean,
    load_limits,
)
from ninelives.compare import (
    SIGNIFICANCE,
    PairedCell,
    mcnemar_p,
    pair_successes,
    paired_difference_interval,
)
from ninelives.failure_causes import (
    RULES,
    RULES_PATH,
    UNKNOWN,
    Run,
    broken,
    load_rules,
    margins,
    read_rows,
)
from ninelives.provenance import git_sha
from ninelives.train_config import SCENARIO_STAGE, VALIDATION_SEEDS
from ninelives_sim import text_hash

log = logging.getLogger(__name__)

# The chance that a gap of `smallest_visible_gap` is called better or worse.
POWER = 0.8
NOT_RECORDED = "not recorded"
CAUSE_ORDER = (*(rule.name for rule in RULES), UNKNOWN, NOT_RECORDED)
# What every batch of a comparison must share. A setting that explains another's difference
# comes first, so that the error names it.
SHARED_SETTINGS = (
    "stage",
    "mode",
    "widened",
    "randomized",
    "randomize_mode",
    "car",
    "car_model_hash",
    "physics_hash",
    "mujoco_version",
    # The scenarios.toml that drew the runs.
    "generator_config_hash",
    "obstacles_hash",
    "physics_fingerprint_platform",
    "physics_fingerprint",
)
# What the batches of one arm must also share.
ARM_SETTINGS = ("controller", "controller_config_hash")
# What a seed draws before its flight, and so the only things a group may be chosen by.
DRAWN = ("preset", "strength", "spin_axis")
REQUIRED_COLUMNS = (
    "batch_id",
    "seed",
    "policy_hash",
    "git_sha",
    "mcap_path",
    *ARM_SETTINGS,
    *DRAWN,
)
NOTES = (
    "Gaps are candidate minus baseline success rate. interval_95 is not adjusted for the "
    "number of candidates; p_holm and the verdict are (Holm).",
    "With one batch each, the interval (Wald) and the p-value (exact McNemar) are worked "
    "out differently, so near the line the interval can leave out 0 while the verdict is "
    "unclear.",
    "smallest_visible_gap is approximate: a true gap of that size would be called better or "
    "worse about 4 times in 5.",
    "The clean landing gap is worked out as the success gap is, and its interval is not "
    "adjusted for the number of candidates. It does not change the verdict.",
    "Causes are likely causes, not proof. Recordings are paths from the storage root, one per "
    "batch in its arm's order, null where that run was not recorded.",
)


@dataclass(frozen=True)
class Batch:
    """One `runs` table: its rows by seed."""

    path: Path
    runs: Mapping[int, Run]

    @property
    def header(self) -> Run:
        """A row, for the columns every run of a batch shares."""
        return next(iter(self.runs.values()))


@dataclass(frozen=True)
class Estimate:
    """Candidate minus baseline success rate, as one test judges it."""

    test: str
    # What the result says something about.
    scope: str
    gap: float
    # 0 if the data give no spread.
    standard_error: float
    # Of Student's t; None for the normal distribution.
    df: float | None
    interval: tuple[float, float] | None
    p: float | None
    # Why the data cannot tell, whatever the gap.
    reason: str | None = None


TWO_BATCHES = "one batch in each arm: about these two policies, not the training recipe"
ONE_FIXED = "one arm is a single batch, taken as fixed: about that one controller or policy"
TRAINING_SEEDS = "several training seeds in each arm: about the two training recipes"
NO_SPREAD = (
    "each arm's training seeds all passed equally many runs, so there is no spread to judge by"
)
NO_DIFFERENCE = "no run was passed by one policy and failed by the other"


def paired_estimate(cell: PairedCell) -> Estimate:
    """One policy against another, run by run: McNemar's test and the paired interval."""
    gain = cell.only_candidate - cell.only_baseline
    differing = cell.only_candidate + cell.only_baseline
    return Estimate(
        test="paired McNemar",
        scope=TWO_BATCHES,
        gap=gain / cell.episodes,
        standard_error=math.sqrt(differing - gain * gain / cell.episodes) / cell.episodes,
        df=None,
        # A zero-width interval would read as certainty.
        interval=paired_difference_interval(cell) if differing else None,
        p=mcnemar_p(cell.only_baseline, cell.only_candidate),
        reason=None if differing else NO_DIFFERENCE,
    )


def t_estimate(test: str, scope: str, gap: float, standard_error: float, df: float) -> Estimate:
    half = float(stats.t.ppf(1 - SIGNIFICANCE / 2, df)) * standard_error
    p = 2 * float(stats.t.sf(abs(gap) / standard_error, df))
    return Estimate(test, scope, gap, standard_error, df, (gap - half, gap + half), p)


def one_sample_estimate(gaps: Sequence[float]) -> Estimate:
    """A t test of the per-seed gaps to the single batch of the other arm."""
    test, gap = "one-sample t on per-seed gaps", fmean(gaps)
    if len(set(gaps)) == 1:
        return Estimate(test, ONE_FIXED, gap, 0.0, None, None, None, NO_SPREAD)
    return t_estimate(test, ONE_FIXED, gap, stdev(gaps) / math.sqrt(len(gaps)), len(gaps) - 1)


def welch_estimate(baseline: Sequence[float], candidate: Sequence[float]) -> Estimate:
    """Welch's t test between the two arms' per-seed success rates."""
    test, gap = "Welch t on per-seed means", fmean(candidate) - fmean(baseline)
    if len(set(baseline)) == 1 and len(set(candidate)) == 1:
        return Estimate(test, TRAINING_SEEDS, gap, 0.0, None, None, None, NO_SPREAD)
    arms = (baseline, candidate)
    parts = [variance(rates) / len(rates) for rates in arms]
    total = sum(parts)
    df = total**2 / sum(part**2 / (len(rates) - 1) for part, rates in zip(parts, arms, strict=True))
    return t_estimate(test, TRAINING_SEEDS, gap, math.sqrt(total), df)


# Whether a run passed, by whichever score is being compared.
Passed = Callable[[Run], bool]


def landed(run: Run) -> bool:
    return run["success"]


def successes(batch: Batch, seeds: Sequence[int], passed: Passed = landed) -> dict[int, bool]:
    return {seed: passed(batch.runs[seed]) for seed in seeds}


def success_rates(
    arm: Sequence[Batch], seeds: Sequence[int], passed: Passed = landed
) -> list[float]:
    """Each batch's share of `seeds` that `passed`."""
    return [sum(successes(batch, seeds, passed).values()) / len(seeds) for batch in arm]


def estimate_gap(
    baseline: Sequence[Batch],
    candidate: Sequence[Batch],
    seeds: Sequence[int],
    passed: Passed = landed,
) -> Estimate:
    """The test that suits the two arms' numbers of batches."""
    if len(baseline) == len(candidate) == 1:
        cell = pair_successes(
            successes(baseline[0], seeds, passed), successes(candidate[0], seeds, passed)
        )
        return paired_estimate(cell)
    base = success_rates(baseline, seeds, passed)
    new = success_rates(candidate, seeds, passed)
    if len(base) == 1 or len(new) == 1:
        return one_sample_estimate([after - before for before in base for after in new])
    return welch_estimate(base, new)


def holm(p_values: Sequence[float]) -> list[float]:
    """Holm's step-down adjustment, in the order given."""
    adjusted = [0.0] * len(p_values)
    largest = 0.0
    ascending = sorted(range(len(p_values)), key=p_values.__getitem__)
    for rank, index in enumerate(ascending):
        largest = max(largest, min(1.0, (len(p_values) - rank) * p_values[index]))
        adjusted[index] = largest
    return adjusted


def verdict(estimate: Estimate, adjusted_p: float) -> str:
    if estimate.p is None or adjusted_p >= SIGNIFICANCE:
        return "unclear"
    return "better" if estimate.gap > 0 else "worse"


def smallest_visible_gap(estimate: Estimate, candidates: int) -> float | None:
    """The gap this comparison would call better or worse about `POWER` of the time, were it
    the true one, at the strictest of Holm's levels. Approximate; None without a spread."""
    if estimate.standard_error == 0:
        return None
    distribution = stats.norm if estimate.df is None else stats.t(estimate.df)
    quantiles = distribution.ppf(1 - SIGNIFICANCE / (2 * candidates)) + distribution.ppf(POWER)
    return float(quantiles) * estimate.standard_error


def read_batch(path: Path) -> Batch:
    rows = read_rows(path)
    missing = [name for name in REQUIRED_COLUMNS if name not in rows[0]]
    if missing:
        raise ValueError(f"{path} lacks {', '.join(missing)}; rebuild its tables")
    runs = {row["seed"]: row for row in rows}
    if len(runs) != len(rows) or len({row["batch_id"] for row in rows}) != 1:
        raise ValueError(f"{path} must hold one batch, with each seed once")
    return Batch(path, runs)


def require_equal(field: str, left: object, right: object, first: Batch, other: Batch) -> None:
    if left != right:
        raise ValueError(f"{field} differs: {left!r} in {first.path}, {right!r} in {other.path}")


def setting(batch: Batch, name: str) -> Any:  # noqa: ANN401
    """A batch's value of one of `SHARED_SETTINGS`."""
    if name != "generator_config_hash":
        return batch.header.get(name)
    # One recorded run gives an older batch its hash, as in sql/broken_or_fixed.sql.
    hashes = sorted({run[name] for run in batch.runs.values() if run.get(name) is not None})
    if len(hashes) > 1:
        raise ValueError(f"{batch.path} holds runs of several {name}: {', '.join(hashes)}")
    return hashes[0] if hashes else None


def known_settings(batch: Batch) -> dict[str, Any]:
    """The batch's `SHARED_SETTINGS` that apply to it, refusing one it does not know."""
    applies = {
        "randomize_mode": batch.header.get("randomized"),
        "obstacles_hash": batch.header.get("stage") == SCENARIO_STAGE,
    }
    known = {}
    for name in SHARED_SETTINGS:
        if not applies.get(name, True):
            continue
        known[name] = setting(batch, name)
        if known[name] in (None, fingerprint.NO_FINGERPRINT):
            raise ValueError(
                f"{name} of {batch.path} is unknown ({known[name]!r}), so it cannot be "
                "compared; rerun the eval and rebuild its tables"
            )
    return known


def require_same_draws(first: Batch, other: Batch) -> None:
    """Refuses other seeds, or a seed that drew another start."""
    if first.runs.keys() != other.runs.keys():
        only = sorted(first.runs.keys() ^ other.runs.keys())
        raise ValueError(
            f"seeds differ: {first.path} has {len(first.runs)} from {min(first.runs)} to "
            f"{max(first.runs)}, {other.path} has {len(other.runs)} from {min(other.runs)} "
            f"to {max(other.runs)}; only one of them has {only[:5]}"
        )
    for seed, run in first.runs.items():
        for name in DRAWN:
            require_equal(f"seed {seed}: {name}", run[name], other.runs[seed][name], first, other)


def require_comparable(batches: Sequence[Batch]) -> dict[str, Any]:
    """The settings all `batches` share; refuses any that differ."""
    first, *others = batches
    shared = known_settings(first)
    for other in others:
        settings = known_settings(other)
        # `stage` and `randomized` come first, so both have the same settings from here on.
        for name, value in shared.items():
            require_equal(name, value, settings[name], first, other)
        require_same_draws(first, other)
    return shared


def require_one_recipe(label: str, arm: Sequence[Batch]) -> None:
    """Refuses an arm that mixes controllers or holds a policy twice."""
    if not arm:
        raise ValueError(f"{label} has no batch")
    first = arm[0]
    policies: dict[str | None, Path] = {}
    for batch in arm:
        for name in ARM_SETTINGS:
            require_equal(
                f"{name} within {label}", first.header[name], batch.header[name], first, batch
            )
        policy = batch.header["policy_hash"]
        if policy in policies:
            raise ValueError(
                f"{label} holds policy_hash {policy!r} twice, in {policies[policy]} and "
                f"{batch.path}; give one batch per training seed"
            )
        policies[policy] = batch.path


def group_rule(group: str) -> Callable[[Run], bool]:
    """Whether a run is in `group`: preset=<name>, spin_axis=<name> or strength>=<x>."""
    name, at_least, limit_text = group.partition(">=")
    if name == "strength" and at_least:
        try:
            limit = float(limit_text)
        except ValueError:
            limit = math.nan
        if math.isfinite(limit):
            return lambda run: run["strength"] is not None and run["strength"] >= limit
    name, equals, value = group.partition("=")
    if name in ("preset", "spin_axis") and equals and value:
        return lambda run: run[name] == value
    raise ValueError(
        f'group must be preset=<name>, spin_axis=<name> or "strength>=<x>", not {group!r}'
    )


def run_causes(run: Run, limits: Mapping[str, float]) -> list[str]:
    """A failed run's likely causes. Most rules need the recording, so a run without one is
    "not recorded" rather than judged by the rest."""
    if run["mcap_path"] is None:
        return [NOT_RECORDED]
    return broken(margins(run, limits)) or [UNKNOWN]


def changed_runs(
    baseline: Sequence[Batch],
    candidate: Sequence[Batch],
    seeds: Sequence[int],
    limits: Mapping[str, float],
    fixed: bool,
) -> dict[str, Any]:
    """The fixed runs (every baseline batch failed and every candidate batch passed) or,
    without `fixed`, the broken ones (the reverse), with the causes of the failures."""
    failing, passing = (baseline, candidate) if fixed else (candidate, baseline)
    runs = []
    for seed in seeds:
        if any(batch.runs[seed]["success"] for batch in failing):
            continue
        if not all(batch.runs[seed]["success"] for batch in passing):
            continue
        found = {cause for batch in failing for cause in run_causes(batch.runs[seed], limits)}
        runs.append(
            {
                "seed": seed,
                "causes": [cause for cause in CAUSE_ORDER if cause in found],
                "baseline_recordings": [batch.runs[seed]["mcap_path"] for batch in baseline],
                "candidate_recordings": [batch.runs[seed]["mcap_path"] for batch in candidate],
            }
        )
    counts = Counter(cause for run in runs for cause in run["causes"])
    return {
        "count": len(runs),
        "causes": {cause: counts[cause] for cause in CAUSE_ORDER if counts[cause]},
        "runs": runs,
    }


def clean_gap(
    baseline: Sequence[Batch],
    candidate: Sequence[Batch],
    seeds: Sequence[int],
    limits: Limits,
) -> dict[str, Any] | str:
    """The candidate's clean landing rate minus the baseline's; "not measured" if any run
    of either lacks a measure."""
    runs = [batch.runs[seed] for batch in (*baseline, *candidate) for seed in seeds]
    if any(is_clean(run, limits) is None for run in runs):
        return NOT_MEASURED
    estimate = estimate_gap(baseline, candidate, seeds, lambda run: is_clean(run, limits) is True)
    return {
        "gap": estimate.gap,
        "interval_95": None if estimate.interval is None else list(estimate.interval),
        "clearly_lower": estimate.interval is not None and estimate.interval[1] < 0,
        "reason": estimate.reason,
    }


def arm_summary(arm: Sequence[Batch], seeds: Sequence[int], limits: Limits) -> dict[str, Any]:
    return {
        **{name: arm[0].header[name] for name in ARM_SETTINGS},
        "success_rate": fmean(success_rates(arm, seeds)),
        "batches": [
            {
                "batch_id": batch.header["batch_id"],
                "policy_hash": batch.header["policy_hash"],
                "git_sha": batch.header["git_sha"],
                "successes": sum(successes(batch, seeds).values()),
                **count_landings([batch.runs[seed] for seed in seeds], limits),
            }
            for batch in arm
        ],
    }


def compare_policies(
    baseline: Sequence[Path],
    candidates: Mapping[str, Sequence[Path]],
    group: str | None = None,
    allow_exam_seeds: bool = False,
) -> dict[str, Any]:
    """Each candidate arm against the `baseline` arm, as JSON-ready data. An arm lists `runs`
    Parquet files, one per training seed. `group` keeps only the seeds whose start it names
    (`group_rule`). Seeds of `VALIDATION_SEEDS.stop` and up are the exam's and refused unless
    `allow_exam_seeds`. Raises ValueError for batches that cannot be compared."""
    if not candidates:
        raise ValueError("name at least one candidate")
    base = [read_batch(path) for path in baseline]
    arms = {name: [read_batch(path) for path in paths] for name, paths in candidates.items()}
    require_one_recipe("the baseline", base)
    for name, arm in arms.items():
        require_one_recipe(f"candidate {name}", arm)
    settings = require_comparable([*base, *(batch for arm in arms.values() for batch in arm)])
    flown = sorted(base[0].runs)
    if not allow_exam_seeds and flown[-1] >= VALIDATION_SEEDS.stop:
        raise ValueError(
            f"seed {flown[-1]} is an exam seed ({VALIDATION_SEEDS.stop} and up), which only "
            "the exam command may compare"
        )
    in_group = None if group is None else group_rule(group)
    seeds = [seed for seed in flown if in_group is None or in_group(base[0].runs[seed])]
    if not seeds:
        raise ValueError(f"no run is in the group {group!r}")

    limits = load_rules()
    clean_limits = load_limits()
    estimates = {name: estimate_gap(base, arm, seeds) for name, arm in arms.items()}
    adjusted = holm([1.0 if found.p is None else found.p for found in estimates.values()])
    results = {}
    for (name, estimate), adjusted_p in zip(estimates.items(), adjusted, strict=True):
        arm = arms[name]
        results[name] = {
            **arm_summary(arm, seeds, clean_limits),
            "clean_landing_gap": clean_gap(base, arm, seeds, clean_limits),
            "test": estimate.test,
            "scope": estimate.scope,
            "gap": estimate.gap,
            "interval_95": None if estimate.interval is None else list(estimate.interval),
            "p": estimate.p,
            "p_holm": None if estimate.p is None else adjusted_p,
            "verdict": verdict(estimate, adjusted_p),
            "reason": estimate.reason,
            "smallest_visible_gap": smallest_visible_gap(estimate, len(arms)),
            "fixed": changed_runs(base, arm, seeds, limits, fixed=True),
            "broken": changed_runs(base, arm, seeds, limits, fixed=False),
        }
    return {
        "what": "Candidate policies compared with a baseline on the same seeds.",
        "notes": list(NOTES),
        "git_sha": git_sha(),
        "settings": settings,
        "seeds": {"first": flown[0], "last": flown[-1], "flown": len(flown)},
        "group": group,
        "runs": len(seeds),
        "failure_rules": limits,
        "failure_rules_hash": text_hash([RULES_PATH.read_text()]),
        "clean_landing_limits": vars(clean_limits),
        "baseline": arm_summary(base, seeds, clean_limits),
        "candidates": results,
    }


def verdict_line(name: str, result: Mapping[str, Any], baseline_rate: float) -> str:
    """One candidate's result for a person to read; gaps are in percentage points."""
    line = (
        f"{name}: {result['verdict']}. Success {result['success_rate']:.1%} against "
        f"{baseline_rate:.1%}, gap {100 * result['gap']:+.1f} points"
    )
    if result["interval_95"] is not None:
        low, high = result["interval_95"]
        line += f" (95% interval {100 * low:+.1f} to {100 * high:+.1f})"
    line += f", {result['fixed']['count']} fixed, {result['broken']['count']} broken"
    if result["smallest_visible_gap"] is not None:
        line += f", smallest gap it could see {100 * result['smallest_visible_gap']:.1f} points"
    if result["reason"] is not None:
        line += f" ({result['reason']})"
    return line


def clean_gap_text(found: Mapping[str, Any] | str) -> str:
    """`clean_gap` for a person to read; the gap is in percentage points."""
    if isinstance(found, str):
        return f"clean landing gap {found}"
    text = f"clean landing gap {100 * found['gap']:+.1f} points"
    if found["interval_95"] is not None:
        low, high = found["interval_95"]
        text += f" (95% interval {100 * low:+.1f} to {100 * high:+.1f})"
    if found["clearly_lower"]:
        text += ", clearly lower"
    if found["reason"] is not None:
        text += f" ({found['reason']})"
    return text


def score_lines(comparison: Mapping[str, Any]) -> list[str]:
    """Every batch's landings and clean landings, then each candidate's clean gap."""
    arms = {"baseline": comparison["baseline"], **comparison["candidates"]}
    lines = [
        f"{name} {batch['batch_id']}: {count_text(batch)}"
        for name, arm in arms.items()
        for batch in arm["batches"]
    ]
    return lines + [
        f"{name}: {clean_gap_text(result['clean_landing_gap'])}"
        for name, result in comparison["candidates"].items()
    ]


def named_candidates(values: Sequence[Sequence[str]]) -> dict[str, list[Path]]:
    """`--candidate`'s values, each a name followed by its files."""
    candidates: dict[str, list[Path]] = {}
    for name, *files in values:
        if not files or name.endswith(".parquet"):
            raise ValueError(
                f"--candidate takes a name and then its runs files, not {name!r} first"
            )
        if name in candidates:
            raise ValueError(f"two candidates are named {name!r}")
        candidates[name] = [Path(file) for file in files]
    return candidates


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Compare policies on the same seeds.")
    parser.add_argument(
        "--baseline", type=Path, nargs="+", required=True, metavar="RUNS", help="its runs tables"
    )
    parser.add_argument(
        "--candidate",
        nargs="+",
        action="append",
        required=True,
        metavar=("NAME", "RUNS"),
        help="a name and its runs tables; repeat for more candidates",
    )
    parser.add_argument("--group", help='preset=<name>, spin_axis=<name> or "strength>=<x>"')
    parser.add_argument("--out", type=Path, help="the report's file (default: print it)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        comparison = compare_policies(args.baseline, named_candidates(args.candidate), args.group)
        if args.out is not None:
            args.out.write_text(json.dumps(comparison, separators=(",", ":")) + "\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    for name, result in comparison["candidates"].items():
        log.info(verdict_line(name, result, comparison["baseline"]["success_rate"]))
    log.info("\n".join(score_lines(comparison)))
    if args.out is None:
        print(json.dumps(comparison, indent=2))
    else:
        log.info(f"wrote {args.out}")


if __name__ == "__main__":
    main()

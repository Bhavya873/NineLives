"""Works out the proposed settle time limit of configs/clean_landing.toml, and scores PD
and the shipped Hybrid with it (docs/TECHNICAL.md §8).

    python -m ninelives.measure_clean_landings --settle-limit
    python -m ninelives.measure_clean_landings

Both fly the reported car on MuJoCo in Limited air, Stages A and F. `--settle-limit` works
out the limit from PD's landings and writes results/clean_landing_settle_limit.json; without
it, results/clean_landings.json is written.
"""

import argparse
import json
import logging
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ninelives.clean_landing import Limits, broken_limits, count_landings, load_limits
from ninelives.eval import evaluate, positive_int
from ninelives.mujoco_batch import refuse_faults
from ninelives.provenance import git_sha
from ninelives.sim_config import REPO_ROOT
from ninelives_sim import physics_dt_s

log = logging.getLogger(__name__)

RESULT_PATH = REPO_ROOT / "results" / "clean_landings.json"
SETTLE_PATH = REPO_ROOT / "results" / "clean_landing_settle_limit.json"
CAR = "reported"
MODE = "realistic"
STAGES = ("A", "F")
EPISODES = 1000
# The limit comes from these seeds.
SETTLE_FIRST_SEED = 28_740_000
# The scores are of the seeds results/pd_vs_hybrid_reported_*.json flew, not the limit's own.
SCORE_FIRST_SEED = 28_400_000
PERCENTILE = 95
# The limit is rounded up to a whole number of these.
ROUND_TO_S = 0.1
SHARED_SETTINGS = ("simulator", "mujoco_version", "physics_hash", "car_model_hash")


def fly(controller: str, stage: str, first_seed: int, episodes: int) -> dict[str, Any]:
    """One controller's report, refused if MuJoCo broke a run."""
    report = evaluate(controller, stage, MODE, episodes, first_seed, simulator="mujoco", car=CAR)
    refuse_faults(report["summary"], f"{controller} on Stage {stage}")
    return report


def percentile_limit_s(settle_times_s: Sequence[float]) -> float:
    """The nearest-rank `PERCENTILE`th percentile of `settle_times_s`, rounded up to
    `ROUND_TO_S`."""
    if not settle_times_s:
        raise ValueError("no landing has a settle time, so there is no limit to work out")
    steps = sorted(round(time_s / physics_dt_s()) for time_s in settle_times_s)
    rank = math.ceil(PERCENTILE * len(steps) / 100)
    steps_per_unit = round(ROUND_TO_S / physics_dt_s())
    return round(math.ceil(steps[rank - 1] / steps_per_unit) * ROUND_TO_S, 1)


def settle_limit(limits: Limits, first_seed: int, episodes: int) -> dict[str, Any]:
    """The limit from PD's landings that keep every other limit, with what flew, how many of
    each stage it came from and how many had no settle time and so were left out."""
    times_s: list[float] = []
    stages = {}
    settings: dict[str, Any] = {}
    for stage in STAGES:
        report = fly("pd", stage, first_seed, episodes)
        settings = {name: report[name] for name in SHARED_SETTINGS}
        kept = [
            row
            for row in report["episodes"]
            if row["success"] and broken_limits(row, limits) in ([], ["settle_time"])
        ]
        settled = [
            row["settle_after_landing_s"]
            for row in kept
            if row["settle_after_landing_s"] is not None
        ]
        stages[stage] = {"landings": len(settled), "never_settled": len(kept) - len(settled)}
        times_s += settled
    return {
        "what": "The proposed settle time limit of configs/clean_landing.toml.",
        **run_header(first_seed, episodes, settings),
        "max_s": percentile_limit_s(times_s),
        "stages": stages,
    }


def run_header(first_seed: int, episodes: int, settings: dict[str, Any]) -> dict[str, Any]:
    """What a results file says of the runs it flew."""
    return {
        "git_sha": git_sha(),
        "car": CAR,
        "mode": MODE,
        "seeds": {"first": first_seed, "episodes": episodes},
        **settings,
    }


def scores(limits: Limits, first_seed: int, episodes: int) -> dict[str, Any]:
    """PD's and the shipped Hybrid's landings and clean landings on each stage."""
    results: dict[str, Any] = {}
    settings: dict[str, Any] = {}
    for stage in STAGES:
        for controller in ("pd", "hybrid"):
            report = fly(controller, stage, first_seed, episodes)
            settings = {name: report[name] for name in SHARED_SETTINGS}
            results.setdefault(stage, {})[controller] = {
                "policy_hash": report["policy_hash"],
                "controller_config_hash": report["controller_config_hash"],
                **count_landings(report["episodes"], limits),
            }
    return {
        "what": "Landings and clean landings of PD and the shipped Hybrid.",
        "notes": [
            "rejected_landings counts the landings that break each limit. One landing can "
            "break several, so the counts do not add up to the landings that are not clean.",
            "No policy was trained on this car.",
        ],
        **run_header(first_seed, episodes, settings),
        "limits": vars(limits),
        "stages": results,
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Measure clean landings.")
    parser.add_argument(
        "--settle-limit", action="store_true", help="work out the settle time limit instead"
    )
    parser.add_argument("--episodes", type=positive_int, default=EPISODES)
    parser.add_argument("--out", type=Path, help="the results file")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        limits = load_limits()
        if args.settle_limit:
            out = args.out or SETTLE_PATH
            result = settle_limit(limits, SETTLE_FIRST_SEED, args.episodes)
        else:
            out = args.out or RESULT_PATH
            result = scores(limits, SCORE_FIRST_SEED, args.episodes)
        out.write_text(json.dumps(result, indent=2) + "\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    log.info(f"wrote {out}")


if __name__ == "__main__":
    main()

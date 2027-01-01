"""The first report of likely causes: PD and the shipped Hybrid with the reported car on
MuJoCo, Stages A and F, every run recorded (docs/run-analysis.md).

    python -m ninelives.measure_failure_causes

It also checks each rule's margin on those runs against a verdict the margin code did not
compute, and names every disagreement. Writes results/failure_causes.json. Recordings and
tables go to a temporary folder.
"""

import argparse
import json
import logging
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import duckdb

from ninelives.eval import evaluate, positive_int, write_report
from ninelives.failure_causes import (
    RULES,
    RULES_PATH,
    likely_causes,
    load_rules,
    margins,
    read_runs,
)
from ninelives.mujoco_batch import refuse_faults
from ninelives.provenance import git_sha
from ninelives.recording import RecordRequest
from ninelives.run_measures import CarFacts, car_facts
from ninelives.run_storage import RunStorage
from ninelives.run_tables import build_tables
from ninelives.sim_config import REPO_ROOT, SimInputs
from ninelives_sim import text_hash, throttle_at_limit, touch_distance_m

log = logging.getLogger(__name__)

RESULT_PATH = REPO_ROOT / "results" / "failure_causes.json"
CAR = "reported"
MODE = "realistic"
CONTROLLERS = ("pd", "hybrid")
STAGES = ("A", "F")
FIRST_SEED = 28_400_000
EPISODES = 1000
# What every report of the first report shares, so it is listed once.
SHARED_SETTINGS = (
    "simulator",
    "mujoco_version",
    "physics_hash",
    "car_model_hash",
    "controller_config_hash",
)


def flight_verdicts(samples: Path, facts: CarFacts, max_share: float) -> dict[int, dict[str, bool]]:
    """From the recorded steps in flight: whether the thrust ever faded for lack of air, and
    whether a nozzle was told to open fully for `max_share` of them or more."""
    shares = ", ".join(
        f"avg((valve_command[{nozzle + 1}] >= {throttle_at_limit()})::int)"
        for nozzle, present in enumerate(facts.has_nozzle)
        if present
    )
    query = f"""
        SELECT seed, bool_or(thrust_gate < 1), greatest({shares}) >= {max_share}
        FROM read_parquet(?)
        WHERE NOT (
            list_bool_or(wheel_contact)
            OR len(list_filter(
                contacts, lambda c: c.part <= 1 AND c.distance_m <= {touch_distance_m()}
            )) > 0
        )
        GROUP BY seed
    """
    with duckdb.connect() as connection:
        rows = connection.execute(query, [str(samples)]).fetchall()
    return {
        seed: {"out_of_air": faded, "thruster_at_limit": at_limit} for seed, faded, at_limit in rows
    }


def row_verdicts(
    run: Mapping[str, Any], limits: Mapping[str, float], safe_speed_m_s: float
) -> dict[str, bool | None]:
    """The verdicts the run's report row gives by itself, None where it gives none."""
    heading = run["landing_heading_error_deg"]
    fall = run["touchdown_fall_m_s"]
    return {
        "wrong_heading": None if heading is None else heading >= limits["wrong_heading"],
        "late_braking": None if fall is None else fall > safe_speed_m_s,
        "hard_hit": run["crash_cause"] == "hard_impact",
    }


def agreement(
    runs: Sequence[Mapping[str, Any]],
    samples: Path,
    limits: Mapping[str, float],
    facts: CarFacts,
) -> dict[str, Any]:
    """For each rule, on how many runs its margin's sign and the independent verdict agree,
    which differ, and why the others could not be compared."""
    from_flight = flight_verdicts(samples, facts, limits["thruster_at_limit"])
    results = {
        rule.name: {"agree": 0, "mismatched": [], "not_compared": Counter()} for rule in RULES
    }
    for run in runs:
        verdicts = row_verdicts(run, limits, facts.safe_speed_m_s)
        verdicts |= from_flight.get(run["seed"], {})
        for name, margin in margins(run, limits).items():
            verdict = verdicts.get(name)
            if margin is None or verdict is None:
                reason = "no margin" if margin is None else "no independent verdict"
                results[name]["not_compared"][reason] += 1
            elif (margin <= 0) == verdict:
                results[name]["agree"] += 1
            else:
                results[name]["mismatched"].append({"seed": run["seed"], "margin": margin})
    return results


def fly_batch(
    controller: str, stage: str, first_seed: int, episodes: int, work: Path
) -> tuple[dict[str, Any], list[dict[str, Any]], Path]:
    """One recorded eval and its tables: the report, the `runs` rows and the `samples` file."""
    recordings = work / "recordings" / f"{controller}_{stage}"
    report = evaluate(
        controller,
        stage,
        MODE,
        episodes,
        first_seed,
        simulator="mujoco",
        car=CAR,
        record=RecordRequest("all", recordings),
    )
    refuse_faults(report["summary"], f"{controller} on stage {stage}")
    report_path = write_report(report, work / "report")
    storage = RunStorage(work, limit_bytes=1)
    runs_path, samples_path = build_tables(report_path, recordings, storage)
    return report, read_runs(runs_path), samples_path


def measure(first_seed: int, episodes: int) -> dict[str, Any]:
    """The whole report, as written to results/failure_causes.json."""
    limits = load_rules()
    facts = car_facts(SimInputs.read(CAR), MODE)
    batches, checks, shared = [], {}, {}
    for controller in CONTROLLERS:
        for stage in STAGES:
            # One batch at a time: its recordings and tables take over a GB.
            with tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary).resolve()
                report, runs, samples = fly_batch(controller, stage, first_seed, episodes, work)
                checks[f"{controller}_{stage}"] = agreement(runs, samples, limits, facts)
            shared = {key: report[key] for key in SHARED_SETTINGS}
            batches.append(
                {
                    "controller": controller,
                    "stage": stage,
                    "policy_hash": report["policy_hash"],
                    "success_rate": report["summary"]["success_rate"],
                    "situations": report["summary"]["situations"],
                    **likely_causes(runs, limits),
                }
            )
            log.info(f"{controller} {stage}: {batches[-1]['rules']}")
    return {
        "what": "Likely causes of PD's and the shipped Hybrid's failed runs. Not proof.",
        "note": "No policy was trained on the reported car, the Hybrid's AI included.",
        "git_sha": git_sha(),
        "car": CAR,
        "mode": MODE,
        "first_seed": first_seed,
        "episodes": episodes,
        **shared,
        "rules": limits,
        "rules_hash": text_hash([RULES_PATH.read_text()]),
        "batches": batches,
        "margin_agreement": checks,
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Report the likely causes of failed runs.")
    parser.add_argument("--seed", type=int, default=FIRST_SEED, help="first episode seed")
    parser.add_argument("--episodes", type=positive_int, default=EPISODES)
    parser.add_argument("--out", type=Path, default=RESULT_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        result = measure(args.seed, args.episodes)
    except (OSError, ValueError, ImportError) as error:
        parser.error(str(error))
    args.out.write_text(json.dumps(result, separators=(",", ":")) + "\n")
    log.info(f"wrote {args.out}")


if __name__ == "__main__":
    main()

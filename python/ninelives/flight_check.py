"""Does the car still fly: PD and the shipped AI on MuJoCo, against a committed baseline.

    python -m ninelives.flight_check                      # exit 1 if success fell too far
    python -m ninelives.flight_check --out report.json    # also save the report
    python -m ninelives.flight_check --update-baseline    # write this platform's baseline

Flies stage A, realistic, on the same 1000 seeds every time, and compares with
results/flight_check/ (CONTRIBUTING.md says how to read it and change it). Linux uses
linux.json once it exists and macos.json until then.
"""

import argparse
import json
import platform
import re
from collections import Counter
from pathlib import Path
from typing import Any

from ninelives.env import performance_cores
from ninelives.mujoco_batch import mujoco_provenance, run_mujoco_eval
from ninelives.provenance import provenance
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import REPO_ROOT, load_sim_config

BASELINE_DIR = REPO_ROOT / "results" / "flight_check"
# platform.system() to the name of that platform's baseline file.
PLATFORM_NAMES = {"Darwin": "macos", "Linux": "linux"}
CONTROLLERS = ("pd", "ai")
SETTINGS: dict[str, Any] = {"stage": "A", "mode": "realistic", "first_seed": 0, "episodes": 1000}
# The check fails when a controller's success falls by more than this many points.
MAX_DROP_POINTS = 3
HASH_FIELDS = (
    "physics_hash",
    "controller_config_hash",
    "policy_hash",
    "car_model_hash",
    "mujoco_version",
)


def fly_controllers(config_json: str, policy_json: str) -> dict[str, dict[str, Any]]:
    """Each controller's summary figures and per-seed outcomes under `config_json`."""
    episodes = SETTINGS["episodes"]
    flown = {}
    for controller in CONTROLLERS:
        text = run_mujoco_eval(
            controller,
            config_json,
            episodes,
            SETTINGS["first_seed"],
            None if controller == "pd" else policy_json,
            threads=min(performance_cores(), episodes),
        )
        report = json.loads(text)
        faults = report["summary"]["simulator_faults"]
        if faults:
            raise ValueError(f"{controller}: MuJoCo broke the car in {faults} runs")
        flown[controller] = controller_result(report["episodes"])
    return flown


def controller_result(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """One controller's part of a report, from the eval's rows."""
    outcomes = [{key: row[key] for key in ("seed", "success", "crash_cause")} for row in rows]
    successes = count_successes(outcomes)
    return {
        "summary": {
            "successes": successes,
            "success_rate": successes / len(rows),
            "crash_causes": count_crash_causes(outcomes),
            "mean_air_used_kg": sum(row["air_used_kg"] for row in rows) / len(rows),
        },
        "episodes": outcomes,
    }


def count_successes(outcomes: list[dict[str, Any]]) -> int:
    return sum(row["success"] for row in outcomes)


def count_crash_causes(outcomes: list[dict[str, Any]]) -> dict[str, int]:
    causes = Counter(row["crash_cause"] for row in outcomes if row["crash_cause"] is not None)
    return dict(sorted(causes.items()))


def flight_report(policy_json: str) -> dict[str, Any]:
    """Flies the committed configs: the report, in the same format as a baseline."""
    config_json = load_sim_config(SETTINGS["mode"], SETTINGS["stage"])
    # Read before flying: the run takes a while, and the files may change under it.
    header = {
        "platform": f"{platform.system()}-{platform.machine()}",
        **provenance(config_json, policy_json),
        **mujoco_provenance(),
        "settings": SETTINGS,
    }
    return {**header, "controllers": fly_controllers(config_json, policy_json)}


def write_report(report: dict[str, Any], path: Path) -> None:
    """Indented JSON with one line per seed, so that a baseline update diffs by seed."""
    text = re.sub(
        r'\{[^{}]*"seed"[^{}]*\}',
        lambda row: json.dumps(json.loads(row[0])),
        json.dumps(report, indent=1),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n")


def baseline_path(system: str, directory: Path = BASELINE_DIR) -> Path:
    """The baseline `system` compares with: its own on Linux once it exists, else macOS's."""
    linux = directory / "linux.json"
    if system == "Linux" and linux.is_file():
        return linux
    return directory / "macos.json"


def own_baseline_path(system: str, directory: Path = BASELINE_DIR) -> Path:
    """The baseline file `--update-baseline` writes on `system`."""
    if system not in PLATFORM_NAMES:
        raise ValueError(f"there is no baseline for {system!r}, only for macOS and Linux")
    return directory / f"{PLATFORM_NAMES[system]}.json"


def read_baseline(path: Path) -> dict[str, Any]:
    """A baseline that flew the same controllers, settings and seeds as this check."""
    try:
        baseline = json.loads(path.read_text())
        settings = baseline["settings"]
        controllers = baseline["controllers"]
        flown = {name: check_outcomes(controllers[name]) for name in controllers}
        hashes_missing = [key for key in HASH_FIELDS if key not in baseline]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"cannot read the baseline {path}: {error!r}") from error
    if hashes_missing:
        raise ValueError(f"the baseline {path} lacks {', '.join(hashes_missing)}")
    if settings != SETTINGS:
        raise ValueError(f"the baseline {path} flew {settings}, this check flies {SETTINGS}")
    if set(flown) != set(CONTROLLERS):
        raise ValueError(f"the baseline {path} holds {sorted(flown)}, not {sorted(CONTROLLERS)}")
    first = SETTINGS["first_seed"]
    seeds = list(range(first, first + SETTINGS["episodes"]))
    for name, outcome_seeds in flown.items():
        if outcome_seeds != seeds:
            raise ValueError(
                f"the baseline {path} does not hold {name}'s seeds {first} to {seeds[-1]} in order"
            )
    return baseline


def check_outcomes(controller: dict[str, Any]) -> list[int]:
    """The seeds of a baseline controller, raising if a figure the check reads is wrong."""
    float(controller["summary"]["mean_air_used_kg"])
    for row in controller["episodes"]:
        cause = row["crash_cause"]
        if not isinstance(row["success"], bool) or not (cause is None or isinstance(cause, str)):
            raise ValueError(f"bad outcome {row!r}")
    return [row["seed"] for row in controller["episodes"]]


def changed_seeds(baseline: dict[str, Any], current: dict[str, Any]) -> int:
    """How many seeds ended differently (success or crash cause)."""
    pairs = zip(baseline["episodes"], current["episodes"], strict=True)
    return sum(before != after for before, after in pairs)


def failed_controllers(baseline: dict[str, Any], report: dict[str, Any]) -> list[str]:
    """The controllers whose success fell by more than `MAX_DROP_POINTS` points."""
    failed = []
    for name in CONTROLLERS:
        before = count_successes(baseline["controllers"][name]["episodes"])
        after = count_successes(report["controllers"][name]["episodes"])
        # In whole runs, so that a drop of exactly the limit passes.
        if (before - after) * 100 > MAX_DROP_POINTS * SETTINGS["episodes"]:
            failed.append(name)
    return failed


def describe(result: dict[str, Any]) -> str:
    """One controller's figures on one line."""
    outcomes = result["episodes"]
    successes = count_successes(outcomes)
    causes = count_crash_causes(outcomes)
    crashes = ", ".join(f"{cause} {count}" for cause, count in causes.items()) or "none"
    return (
        f"success {successes}/{len(outcomes)} ({successes / len(outcomes):.1%}), "
        f"crashes: {crashes}, mean air used {result['summary']['mean_air_used_kg']:.2f} kg"
    )


def comparison(baseline: dict[str, Any], report: dict[str, Any]) -> str:
    """What the check prints: each controller beside the baseline, and any changed input."""
    lines = []
    for name in CONTROLLERS:
        before, after = baseline["controllers"][name], report["controllers"][name]
        lines += [
            f"{name}:",
            f"  baseline: {describe(before)}",
            f"  now:      {describe(after)}",
            f"  seeds changed: {changed_seeds(before, after)}",
        ]
    lines += [
        f"{key} differs: baseline {baseline[key]}, now {report[key]}"
        for key in HASH_FIELDS
        if baseline[key] != report[key]
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="write this platform's baseline instead of comparing with it",
    )
    args = parser.parse_args(argv)
    system = platform.system()
    try:
        update_path = own_baseline_path(system, BASELINE_DIR) if args.update_baseline else None
        report = flight_report(DEFAULT_POLICY_PATH.read_text())
        # Written before comparing, so that a failed check still leaves its report.
        if args.out is not None:
            write_report(report, args.out)
        if update_path is not None:
            write_report(report, update_path)
            for name in CONTROLLERS:
                print(f"{name}: {describe(report['controllers'][name])}")
            print(f"wrote {update_path}")
            return
        path = baseline_path(system, BASELINE_DIR)
        baseline = read_baseline(path)
    except (ValueError, OSError, ImportError) as error:
        parser.error(str(error))
    print(f"baseline: {path} (from {baseline.get('platform')}, {baseline.get('git_sha')})")
    print(comparison(baseline, report))
    failed = failed_controllers(baseline, report)
    if failed:
        raise SystemExit(
            f"FAILED: {', '.join(failed)} success fell by more than {MAX_DROP_POINTS} points"
        )
    print("passed")


if __name__ == "__main__":
    main()

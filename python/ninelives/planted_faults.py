"""Checks that the run measures find faults put into runs on purpose (docs/run-analysis.md).

    python -m ninelives.planted_faults

Flies PD and the shipped Hybrid with the reported car on MuJoCo, each seed without a fault
and with one:

- a lift nozzle stuck shut for the whole run (Stages A and F), the seeds dealt out in four
  blocks, one to a nozzle;
- the car turned 90 degrees shortly before it lands (Stage F).

The detector reads only what a recording holds. The report counts the faults it named,
misnamed and missed, and what it claims on the runs with no fault. Recordings go to a
temporary folder: those of a run with a fault cannot be flown again. Writes
results/planted_faults.json.
"""

import argparse
import json
import logging
import math
import tempfile
import tomllib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ninelives import fingerprint
from ninelives.env import performance_cores
from ninelives.eval import evaluate, positive_int
from ninelives.failure_causes import broken, load_rules, margins
from ninelives.mujoco_batch import MujocoCars, refuse_faults, run_mujoco_eval
from ninelives.provenance import git_sha
from ninelives.recording import RecordRequest, RunRecording
from ninelives.replay_recording import read_run
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.run_measures import (
    LIFT_NOZZLES,
    NOZZLES,
    OPEN_VALVE,
    CarFacts,
    car_facts,
    measure_run,
)
from ninelives.run_samples import sample_rows
from ninelives.sim_config import REPO_ROOT, SimInputs, load_sim_config
from ninelives_sim import mujoco_row_fields

log = logging.getLogger(__name__)

RESULT_PATH = REPO_ROOT / "results" / "planted_faults.json"
CAR = "reported"
MODE = "realistic"
CONTROLLERS = ("pd", "hybrid")
STAGES = ("A", "F")
TURN_STAGE = "F"
FIRST_SEED = 28_400_000
EPISODES = 1000
TURN_DEG = 90.0
# 0.1 s before the landing step.
TURN_STEPS_BEFORE = 12

NAMED, MISNAMED, MISSED = "named", "misnamed", "missed"


def row_slices() -> dict[str, slice]:
    """Where each field is in a car's state row."""
    slices, start = {}, 0
    for name, width in mujoco_row_fields():
        slices[name] = slice(start, start + width)
        start += width
    return slices


def turned_placements(rows: np.ndarray, turn_rad: np.ndarray, wheel_radius_m: float) -> np.ndarray:
    """Where to put each car of `rows` back, turned by `turn_rad` about the world's up axis:
    the same position, velocity and air, its attitude and spin turned. The wheels spin at
    the speed along the nose, which the row does not hold."""
    at = row_slices()
    position = rows[:, at["position_m"]]
    x, y, z, w = rows[:, at["rotation_xyzw"]].T
    velocity = rows[:, at["linear_velocity_m_s"]]
    spin = rows[:, at["angular_velocity_rad_s"]]
    sin, cos = np.sin(turn_rad / 2), np.cos(turn_rad / 2)
    rotation = np.stack([cos * x + sin * z, cos * y + sin * w, cos * z - sin * x,
                         cos * w - sin * y], axis=1)  # fmt: skip
    yaw_sin, yaw_cos = np.sin(turn_rad), np.cos(turn_rad)
    turned_spin = np.stack(
        [
            yaw_cos * spin[:, 0] + yaw_sin * spin[:, 2],
            spin[:, 1],
            yaw_cos * spin[:, 2] - yaw_sin * spin[:, 0],
        ],
        axis=1,
    )
    nose = np.stack([1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)], axis=1)
    wheel_spin = (nose * velocity).sum(axis=1) / wheel_radius_m
    return np.column_stack(
        [position, rotation, velocity, turned_spin, rows[:, at["air_kg"]], wheel_spin]
    ).astype(np.float32)


def turn_before_landing(
    landing_steps: np.ndarray, turn_rad: np.ndarray, wheel_radius_m: float
) -> Callable[[MujocoCars], Callable[[np.ndarray, np.ndarray], None]]:
    """A watcher that turns each car `TURN_STEPS_BEFORE` steps before its landing step (0
    for a car that never lands, which is left alone). Putting a car back shuts its valves
    and zeroes the air it has used."""

    def watcher(cars: MujocoCars) -> Callable[[np.ndarray, np.ndarray], None]:
        step = 0

        def watch(_commands: np.ndarray, active: np.ndarray) -> None:
            nonlocal step
            step += 1
            due = active & (landing_steps == step + TURN_STEPS_BEFORE)
            if due.any():
                cars.batch.place(due, turned_placements(cars.rows, turn_rad, wheel_radius_m))

        return watch

    return watcher


@dataclass(frozen=True)
class Flown:
    """One eval with every run recorded in `folder`."""

    report: dict[str, Any]
    folder: Path

    def measured(self, facts: CarFacts) -> Iterator[tuple[int, list, dict[str, Any]]]:
        """Each run's seed, samples and measures."""
        hybrid = self.report["controller"] == "hybrid"
        landing_steps = {run["seed"]: run["landing_step"] for run in self.report["run_facts"]}
        for seed, landing_step in landing_steps.items():
            samples = sample_rows(read_run(self.folder / f"seed_{seed}.mcap"), "planted", seed)
            yield seed, samples, measure_run(samples, facts, landing_step, hybrid)


def fly_normal(controller: str, stage: str, first_seed: int, episodes: int, folder: Path) -> Flown:
    report = evaluate(
        controller,
        stage,
        MODE,
        episodes,
        first_seed,
        simulator="mujoco",
        car=CAR,
        record=RecordRequest("all", folder),
    )
    refuse_faults(report["summary"], f"{controller} on stage {stage}")
    return Flown(report, folder)


def fly_faulty(
    normal: Flown,
    first_seed: int,
    episodes: int,
    folder: Path,
    change: dict[str, str] | None = None,
    watcher: Callable | None = None,
) -> Flown:
    """Seeds of `normal`'s eval flown again with a fault: the car changed, or interfered
    with in flight."""
    header = {
        key: value
        for key, value in normal.report.items()
        if key not in ("summary", "episodes", "run_facts", fingerprint.KEY)
    }
    inputs = SimInputs.read(CAR)
    stage, controller = header["stage"], header["controller"]
    config = load_sim_config(MODE, stage, change=change, inputs=inputs)
    seeds = range(first_seed, first_seed + episodes)
    recording = RunRecording(
        RecordRequest("all", folder), header, json.loads(config)["scenarios_toml"], seeds, True
    )
    policy = DEFAULT_POLICY_PATH.read_text() if controller == "hybrid" else None
    text = run_mujoco_eval(
        controller,
        config,
        episodes,
        first_seed,
        policy,
        threads=min(performance_cores(), episodes),
        recording=recording,
        urdf=inputs.urdf,
        watcher=watcher,
    )
    report = json.loads(text)
    refuse_faults(report["summary"], f"{controller} on stage {stage} with a fault")
    return Flown({**header, **report}, folder)


def wrong_heading(measures: Mapping[str, Any], limits: Mapping[str, float]) -> bool:
    return "wrong_heading" in broken(margins(measures, limits))


def score_stuck(
    planted: str, samples: Sequence[Mapping[str, Any]], measures: Mapping[str, Any]
) -> tuple[str, str | None]:
    """Whether the stuck nozzle `planted` was named, and why if it was missed."""
    claimed = measures["dead_nozzles"]
    if claimed == [planted]:
        return NAMED, None
    if claimed:
        return MISNAMED, None
    nozzle = NOZZLES.index(planted)
    opened = any(row["valve_opening"][nozzle] > OPEN_VALVE for row in samples)
    return MISSED, "its valve never opened" if not opened else "opened only without air"


def score_turn(
    landing_step: int | None, measures: Mapping[str, Any], limits: Mapping[str, float]
) -> tuple[str, str | None]:
    """Whether the turned car was named "wrong heading", and why if it was missed."""
    if wrong_heading(measures, limits):
        return NAMED, None
    if measures["dead_nozzles"]:
        return MISNAMED, None
    if landing_step is None:
        return MISSED, "never landed, so it was not turned"
    if measures["heading_error_at_landing_deg"] is None:
        return MISSED, "no take-off from the wheels"
    return MISSED, "landed within the limit of its take-off heading"


def tally(scores: Sequence[tuple[str, str | None]]) -> dict[str, Any]:
    outcomes = Counter(outcome for outcome, _ in scores)
    return {
        "runs": len(scores),
        **{outcome: outcomes[outcome] for outcome in (NAMED, MISNAMED, MISSED)},
        "missed_because": dict(Counter(reason for _, reason in scores if reason is not None)),
    }


def normal_claims(normal: Flown, facts: CarFacts, limits: Mapping[str, float]) -> dict[str, int]:
    """What the detector claims of runs with no fault. A wrong heading may be true: the
    kick plate turns the car too."""
    claims = Counter()
    for _, _, measures in normal.measured(facts):
        claims["runs"] += 1
        claims["stuck_nozzle_claimed"] += bool(measures["dead_nozzles"])
        claims["wrong_heading_claimed"] += wrong_heading(measures, limits)
    return dict(claims)


def stuck_nozzle_result(
    normal: Flown, facts: CarFacts, first_seed: int, episodes: int, work: Path
) -> dict[str, Any]:
    scores = []
    block = episodes // len(LIFT_NOZZLES)
    for index, nozzle in enumerate(LIFT_NOZZLES):
        folder = work / f"stuck_{nozzle}"
        faulty = fly_faulty(
            normal, first_seed + index * block, block, folder, change={"stuck_nozzle": nozzle}
        )
        scores += [
            score_stuck(nozzle, samples, measures)
            for _, samples, measures in faulty.measured(facts)
        ]
    return tally(scores)


def turned_result(
    normal: Flown,
    facts: CarFacts,
    limits: Mapping[str, float],
    first_seed: int,
    episodes: int,
    work: Path,
) -> dict[str, Any]:
    runs = normal.report["run_facts"]
    landing_steps = np.array([run["landing_step"] or 0 for run in runs])
    # Left for an odd seed, right for an even one.
    turn_rad = np.array([math.radians(TURN_DEG if run["seed"] % 2 else -TURN_DEG) for run in runs])
    radius_m = car_wheel_radius_m()
    faulty = fly_faulty(
        normal,
        first_seed,
        episodes,
        work / "turned",
        watcher=turn_before_landing(landing_steps, turn_rad, radius_m),
    )
    planted_at = {run["seed"]: run["landing_step"] for run in runs}
    return tally(
        [
            score_turn(planted_at[seed], measures, limits)
            for seed, _, measures in faulty.measured(facts)
        ]
    )


def car_wheel_radius_m() -> float:
    return tomllib.loads(SimInputs.read(CAR).vehicle_toml)["wheels"]["radius_m"]


def measure(first_seed: int, episodes: int) -> dict[str, Any]:
    """The whole check, as written to results/planted_faults.json."""
    limits = load_rules()
    facts = car_facts(SimInputs.read(CAR), MODE)
    cases = []
    for controller in CONTROLLERS:
        for stage in STAGES:
            # One folder at a time: a thousand recordings take hundreds of MB.
            with tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                normal = fly_normal(controller, stage, first_seed, episodes, work / "normal")
                case = {
                    "controller": controller,
                    "stage": stage,
                    "no_fault": normal_claims(normal, facts, limits),
                    "stuck_nozzle": stuck_nozzle_result(normal, facts, first_seed, episodes, work),
                }
                if stage == TURN_STAGE:
                    case["turned_car"] = turned_result(
                        normal, facts, limits, first_seed, episodes, work
                    )
            log.info(f"{controller} {stage}: {case}")
            cases.append(case)
    return {
        "what": "Faults put into runs on purpose, and what the run measures made of them",
        "git_sha": git_sha(),
        "car": CAR,
        "mode": MODE,
        "first_seed": first_seed,
        "episodes": episodes,
        "turned_deg": TURN_DEG,
        "turned_steps_before_landing": TURN_STEPS_BEFORE,
        "rules": limits,
        "cases": cases,
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Plant faults and see whether they are found.")
    parser.add_argument("--seed", type=int, default=FIRST_SEED, help="first episode seed")
    parser.add_argument("--episodes", type=positive_int, default=EPISODES)
    parser.add_argument("--out", type=Path, default=RESULT_PATH)
    args = parser.parse_args(argv)
    if args.episodes % len(LIFT_NOZZLES):
        parser.error(f"--episodes must be a multiple of {len(LIFT_NOZZLES)}, one block a nozzle")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        result = measure(args.seed, args.episodes)
    except (OSError, ValueError, ImportError) as error:
        parser.error(str(error))
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    log.info(f"wrote {args.out}")


if __name__ == "__main__":
    main()

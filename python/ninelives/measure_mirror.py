"""Does the car fly the same to the left as to the right? Flies mirrored pairs on MuJoCo
(`ninelives.mirror`), Stage A, realistic, without randomization or sensor noise.

    python -m ninelives.measure_mirror --tolerance-only   # measured and committed first
    python -m ninelives.measure_mirror

The tolerance is how far the states move when the same flights run with 2 MuJoCo steps a
tick instead of 1: the largest change of any car in position, angle, speed and spin,
until the body or a wheel first touches. A pair's gap is the same measure between a car
and the mirror image of its mirrored twin. It is measured in the air with fixed throttles
(off-centre drawn cars, uneven nozzles, steady wind), then with PD. Last come the landing
rates of PD and the shipped AI, with the paired 95% interval of mirrored minus original.
Writes `results/mirror_test.json`.
"""

import argparse
import json
import logging
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ninelives.compare import pair_successes, paired_difference_interval, wilson_interval
from ninelives.env import performance_cores
from ninelives.eval import positive_int
from ninelives.mirror import (
    STATE_LENGTH,
    mirror_cars,
    mirror_nozzles,
    mirror_states,
    mirror_winds,
)
from ninelives.mujoco_batch import MujocoCars, mujoco_provenance
from ninelives.provenance import provenance
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT, load_sim_config
from ninelives_sim import (
    MujocoEval,
    mujoco_car_fields,
    mujoco_command_fields,
    mujoco_row_fields,
    nozzle_names,
)

log = logging.getLogger(__name__)

RESULT_PATH = REPO_ROOT / "results" / "mirror_test.json"
# This test's own block of seeds (docs/TECHNICAL.md §8).
FIRST_SEED = 28_610_000
PAIRS = 1000
# Longest flight with fixed throttles; most cars touch the ground well before.
AIR_STEPS = 360
CONTROLLERS = ("pd", "ai")
# The numbers of a placement `Batch.place` takes; a state is its first `STATE_LENGTH`.
PLACEMENT_LENGTH = 15
# Where each field of a physics row is.
ROW_ENDS = np.cumsum([width for _, width in mujoco_row_fields()])
ROW = {
    name: slice(end - width, end)
    for (name, width), end in zip(mujoco_row_fields(), ROW_ENDS, strict=True)
}


def touching(rows: np.ndarray) -> np.ndarray:
    """Which cars touch anything, with a wheel or the body, in these physics rows."""
    return rows[:, ROW["wheel_contact"]].any(axis=1) | (rows[:, ROW["contact_count"]][:, 0] > 0)


class Trace:
    """Each car's state after every physics step until it first touches anything."""

    def __init__(self, cars: int) -> None:
        self.flying = np.ones(cars, bool)
        self.states: list[np.ndarray] = []
        self.airborne: list[np.ndarray] = []

    def add(self, rows: np.ndarray, active: np.ndarray) -> None:
        self.flying &= active & ~touching(rows)
        self.states.append(rows[:, :STATE_LENGTH].copy())
        self.airborne.append(self.flying.copy())


def drawn_cars(
    config: str, count: int, rng: np.random.Generator, ranges: dict[str, Any]
) -> np.ndarray:
    """The configs' car `count` times over, its centre of mass and nozzle forces moved
    within scenarios.toml's randomization ranges, as car rows."""
    plain = MujocoCars(1, config, threads=1).batch.car(0)
    names = [name for name, _ in mujoco_car_fields()]
    row = np.concatenate([np.ravel(plain[name]) for name in names]).astype(np.float32)
    cars = np.tile(row, (count, 1))
    ends = np.cumsum([width for _, width in mujoco_car_fields()])
    columns = {
        name: slice(end - width, end)
        for (name, width), end in zip(mujoco_car_fields(), ends, strict=True)
    }
    offset_m = ranges["center_of_mass_offset_m"]
    cars[:, columns["center_of_mass_m"]] += rng.uniform(-offset_m, offset_m, (count, 3))
    low, high = ranges["max_force_factor"]
    cars[:, columns["max_force_n"]] *= rng.uniform(low, high, (count, len(nozzle_names())))
    # The air never runs out, so the tank cannot tell two flights apart.
    cars[:, columns["unlimited_air"]] = 1.0
    return cars


def state_distances(a: np.ndarray, b: np.ndarray) -> dict[str, np.ndarray]:
    """How far apart two sets of states are (cars × `STATE_LENGTH`)."""
    qa, qb = a[:, 3:7].astype(float), b[:, 3:7].astype(float)
    # The turn from one rotation to the other, accurate for small angles.
    vector = qa[:, 3:] * qb[:, :3] - qb[:, 3:] * qa[:, :3] + np.cross(qa[:, :3], qb[:, :3])
    scalar = np.abs((qa * qb).sum(axis=1))
    return {
        "position_m": np.linalg.norm(a[:, 0:3] - b[:, 0:3], axis=1),
        "angle_rad": 2 * np.arctan2(np.linalg.norm(vector, axis=1), scalar),
        "speed_m_s": np.linalg.norm(a[:, 7:10] - b[:, 7:10], axis=1),
        "spin_rad_s": np.linalg.norm(a[:, 10:13] - b[:, 10:13], axis=1),
    }


def largest_per_car(one: Trace, other: Trace, mirrored: bool) -> dict[str, np.ndarray]:
    """Each car's largest distance between two traces while both still fly. With
    `mirrored`, `other` is the mirror image's trace and is mirrored back first."""
    cars = len(one.flying)
    largest: dict[str, np.ndarray] = {}
    for a, b, air_a, air_b in zip(
        one.states, other.states, one.airborne, other.airborne, strict=False
    ):
        distances = state_distances(a, mirror_states(b) if mirrored else b)
        for name, values in distances.items():
            worst = largest.setdefault(name, np.zeros(cars))
            np.maximum(worst, np.where(air_a & air_b, values, 0.0), out=worst)
    return largest


def spread(values: np.ndarray) -> dict[str, float]:
    return {
        "largest": float(values.max()),
        "median": float(np.median(values)),
        "p99": float(np.percentile(values, 99)),
    }


@dataclass(frozen=True)
class FixedThrottles:
    """Cars in the air with throttles that never change, on the C++ batch alone."""

    config: str
    # cars × 15, as `Batch.place` takes them; cars × the car row; cars × 4; cars × nozzles.
    placements: np.ndarray
    cars: np.ndarray
    winds: np.ndarray
    throttles: np.ndarray

    @classmethod
    def draw(cls, config: str, starts: np.ndarray, first_seed: int) -> "FixedThrottles":
        """From `starts`, each car with its own uneven throttles, steady wind, off-centre
        mass and nozzle forces."""
        count, nozzles = len(starts), len(nozzle_names())
        scenarios = tomllib.loads((CONFIGS_DIR / "scenarios.toml").read_text())
        rng = np.random.default_rng(first_seed)
        placements = np.zeros((count, PLACEMENT_LENGTH), np.float32)
        placements[:, :STATE_LENGTH] = starts
        throttles = rng.uniform(0, 1, (count, nozzles)).astype(np.float32)
        winds = np.zeros((count, 4), np.float32)
        winds[:, 0] = rng.uniform(0, scenarios["wind"]["storm"]["mean_speed_m_s"], count)
        winds[:, 2] = 1.0
        winds[:, 3] = rng.uniform(-np.pi, np.pi, count)
        cars = drawn_cars(config, count, rng, scenarios["randomization"])
        return cls(config, placements, cars, winds, throttles)

    def mirrored(self) -> "FixedThrottles":
        placements = self.placements.copy()
        placements[:, :STATE_LENGTH] = mirror_states(self.placements[:, :STATE_LENGTH])
        return FixedThrottles(
            self.config,
            placements,
            mirror_cars(self.cars),
            mirror_winds(self.winds),
            mirror_nozzles(self.throttles),
        )

    def fly(self, steps_per_tick: int = 1) -> Trace:
        count = len(self.placements)
        cars = MujocoCars(
            count,
            self.config,
            threads=min(performance_cores(), count),
            mujoco_steps_per_tick=steps_per_tick,
        )
        everyone = np.ones(count, bool)
        seeds = np.zeros(count, np.uint64)
        cars.batch.place(
            everyone, self.placements, everyone, self.cars, winds=self.winds, wind_seeds=seeds
        )
        width = sum(size for _, size in mujoco_command_fields())
        commands = np.zeros((count, width), np.float32)
        commands[:, : len(nozzle_names())] = self.throttles
        trace = Trace(count)
        for _ in range(AIR_STEPS):
            cars.batch.step(commands, trace.flying, cars.rows)
            trace.add(cars.rows, trace.flying)
            if not trace.flying.any():
                break
        return trace


def fly_controller(
    controller: str,
    config: str,
    starts: np.ndarray,
    first_seed: int,
    policy_json: str | None = None,
    steps_per_tick: int = 1,
) -> tuple[Trace, dict[int, bool]]:
    """`controller` flown from `starts`: its states in the air and each seed's success."""
    count = len(starts)
    flights = MujocoEval(controller, config, count, first_seed, policy_json, starts=starts)
    cars = MujocoCars(
        count,
        config,
        threads=min(performance_cores(), count),
        mujoco_steps_per_tick=steps_per_tick,
    )
    cars.place(flights)
    trace = Trace(count)
    while flights.stepping():
        commands, active = flights.begin_physics_step()
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
        trace.add(cars.rows, active)
    episodes = json.loads(flights.report())["episodes"]
    return trace, {row["seed"]: row["success"] for row in episodes}


def drawn_starts(config: str, pairs: int, first_seed: int) -> np.ndarray:
    """Stage A's own starts for these seeds."""
    flights = MujocoEval("off", config, pairs, first_seed)
    return flights.placements()[1][:, :STATE_LENGTH].copy()


def measure_tolerance(
    config: str, starts: np.ndarray, first_seed: int
) -> dict[str, dict[str, dict[str, float]]]:
    """How far the flights move when each tick takes 2 MuJoCo steps instead of 1."""
    fixed = FixedThrottles.draw(config, starts, first_seed)
    pd_once, _ = fly_controller("pd", config, starts, first_seed)
    pd_twice, _ = fly_controller("pd", config, starts, first_seed, steps_per_tick=2)
    changes = {
        "fixed_throttles": largest_per_car(fixed.fly(), fixed.fly(2), mirrored=False),
        "pd": largest_per_car(pd_once, pd_twice, mirrored=False),
    }
    return {
        case: {name: spread(values) for name, values in quantities.items()}
        for case, quantities in changes.items()
    }


def judged_gap(
    one: Trace, other: Trace, tolerance: dict[str, dict[str, float]]
) -> dict[str, dict[str, Any]]:
    """The gap of the pairs, and whether its largest is above the tolerance."""
    gaps = {}
    for name, values in largest_per_car(one, other, mirrored=True).items():
        above = values > tolerance[name]["largest"]
        gaps[name] = {
            **spread(values),
            "cars_above_tolerance": int(above.sum()),
            "above_tolerance": bool(above.any()),
        }
    return gaps


def landing_rates(original: dict[int, bool], mirrored: dict[int, bool]) -> dict[str, Any]:
    cell = pair_successes(original, mirrored)
    sides = {
        "original": cell.baseline_wins,
        "mirrored": cell.candidate_wins,
    }
    return {
        **{
            side: {
                "successes": wins,
                "rate": wins / cell.episodes,
                "wilson_95": wilson_interval(wins, cell.episodes),
            }
            for side, wins in sides.items()
        },
        "only_original": cell.only_baseline,
        "only_mirrored": cell.only_candidate,
        "mirrored_minus_original": cell.candidate_rate - cell.baseline_rate,
        "paired_95": paired_difference_interval(cell),
    }


def measure(
    pairs: int = PAIRS,
    first_seed: int = FIRST_SEED,
    tolerance_only: bool = False,
    policy: Path = DEFAULT_POLICY_PATH,
) -> dict[str, Any]:
    """The report `results/mirror_test.json` holds."""
    config = load_sim_config()
    policy_json = policy.read_text()
    starts = drawn_starts(config, pairs, first_seed)
    report: dict[str, Any] = {
        "stage": "A",
        "mode": "realistic",
        "first_seed": first_seed,
        "pairs": pairs,
        **provenance(config, policy_json),
        **mujoco_provenance(),
        "tolerance": measure_tolerance(config, starts, first_seed),
    }
    if tolerance_only:
        return report
    fixed = FixedThrottles.draw(config, starts, first_seed)
    report["gap"] = {
        "fixed_throttles": judged_gap(
            fixed.fly(), fixed.mirrored().fly(), report["tolerance"]["fixed_throttles"]
        )
    }
    report["landing"] = {}
    for controller in CONTROLLERS:
        exported = policy_json if controller == "ai" else None
        trace, landed = fly_controller(controller, config, starts, first_seed, exported)
        other, mirrored = fly_controller(
            controller, config, mirror_states(starts), first_seed, exported
        )
        if controller == "pd":
            report["gap"]["pd"] = judged_gap(trace, other, report["tolerance"]["pd"])
        report["landing"][controller] = landing_rates(landed, mirrored)
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--pairs", type=positive_int, default=PAIRS)
    parser.add_argument("--first-seed", type=int, default=FIRST_SEED)
    parser.add_argument("--tolerance-only", action="store_true", help="fly no pairs yet")
    parser.add_argument("--out", type=Path, default=RESULT_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    report = measure(args.pairs, args.first_seed, args.tolerance_only)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    log.info("wrote %s", args.out)


if __name__ == "__main__":
    main()

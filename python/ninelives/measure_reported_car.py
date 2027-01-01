"""Compares the reported car with the current one (docs/reported-car.md).

    python -m ninelives.measure_reported_car

Writes results/reported_car.json: for both cars the thrust to weight and burn times that
follow from their configs, and PD on Stage A, Realistic, on MuJoCo, seeds 0 to 999.
`reported_vs_current` says whether the reported car is better, worse or the same.
"""

import argparse
import json
import logging
import tomllib
from pathlib import Path
from typing import Any

from ninelives.eval import RESULTS_DIR, evaluate, positive_int
from ninelives.mujoco_batch import refuse_faults
from ninelives.sim_config import CARS, DEFAULT_CAR, car_files

log = logging.getLogger(__name__)

OUT_PATH = RESULTS_DIR / "reported_car.json"
GRAVITY_M_S2 = 9.81
EPISODES = 1000
# Nozzle direction axes in the body frame.
FORWARD, UP = 0, 1
# The compared figures, and whether a higher value is the better one.
HIGHER_IS_BETTER = {
    "lift_thrust_to_weight": True,
    "rear_thrust_to_weight": True,
    "burn_time_full_lift_s": True,
    "burn_time_hover_s": True,
    "burn_time_full_rear_s": True,
    "pd_success_rate": True,
    "pd_crash_rate": False,
}
RUN_FIELDS = (
    "physics_hash",
    "controller_config_hash",
    "car_model_hash",
    "mujoco_version",
    "git_sha",
)


def thrust_figures(car: str) -> dict[str, float]:
    """What follows from `car`'s configs in Realistic mode, with no gas used up."""
    files = car_files(car)
    vehicle = tomllib.loads(files.vehicle.read_text())
    mode = tomllib.loads(files.modes.read_text())["realistic"]
    mass_kg = vehicle["chassis"]["dry_mass_kg"]
    gas_kg = mode["tank_capacity_kg"]
    exhaust_m_s = vehicle["thrusters"]["exhaust_speed_m_s"]

    def force_n(axis: int) -> float:
        nozzles = vehicle["thrusters"]["nozzles"]
        return mode["thrust_scale"] * sum(
            n["max_force_n"] for n in nozzles if n["direction"][axis] > 0
        )

    weight_n = mass_kg * GRAVITY_M_S2
    lift_n, rear_n = force_n(UP), force_n(FORWARD)
    return {
        "mass_kg": mass_kg,
        "gas_kg": gas_kg,
        "exhaust_speed_m_s": exhaust_m_s,
        "lift_force_n": lift_n,
        "rear_force_n": rear_n,
        "lift_thrust_to_weight": lift_n / weight_n,
        "rear_thrust_to_weight": rear_n / weight_n,
        "burn_time_full_lift_s": gas_kg * exhaust_m_s / lift_n,
        "burn_time_hover_s": gas_kg * exhaust_m_s / weight_n,
        "burn_time_full_rear_s": gas_kg * exhaust_m_s / rear_n,
    }


def measure_car(car: str, episodes: int) -> dict[str, Any]:
    """`car`'s thrust figures and its PD result on Stage A."""
    report = evaluate("pd", "A", "realistic", episodes, 0, simulator="mujoco", car=car)
    summary = report["summary"]
    refuse_faults(summary, f"PD on the {car} car")
    return {
        **thrust_figures(car),
        "pd_episodes": summary["episodes"],
        "pd_success_rate": summary["success_rate"],
        "pd_crash_rate": summary["crash_rate"],
        "pd_air_per_save_kg": summary["air_per_save_kg"],
        **{field: report[field] for field in RUN_FIELDS},
    }


def verdict(reported: float, current: float, higher_is_better: bool) -> str:
    if reported == current:
        return "same"
    return "better" if (reported > current) == higher_is_better else "worse"


def compare(episodes: int) -> dict[str, Any]:
    """The whole comparison, as written to results/reported_car.json."""
    cars = {car: measure_car(car, episodes) for car in CARS}
    current = cars[DEFAULT_CAR]
    reported = cars["reported"]
    return {
        "stage": "A",
        "mode": "realistic",
        "first_seed": 0,
        "cars": cars,
        "reported_vs_current": {
            figure: verdict(reported[figure], current[figure], higher)
            for figure, higher in HIGHER_IS_BETTER.items()
        },
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Compare the reported car with the current one.")
    parser.add_argument("--episodes", type=positive_int, default=EPISODES, help="seeds from 0")
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        comparison = compare(args.episodes)
    except ValueError as error:
        parser.error(str(error))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
    log.info(f"wrote {args.out}")


if __name__ == "__main__":
    main()

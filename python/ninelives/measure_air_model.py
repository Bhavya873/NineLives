"""Compares the two air models on the reported car (docs/reported-car.md).

    python -m ninelives.measure_air_model

Needs the C++ build. Writes results/air_model.json: for each model, how long a full tank
lasts and its thrust over time with the lift nozzles, the rear ones and both at full, as the
simulator flies them; and PD on Stage A, Realistic, seeds 0 to 999.
`pressure_vs_constant` says whether the pressure model's figures are better, worse or the
same for the car.
"""

import argparse
import json
import logging
import tomllib
from pathlib import Path
from typing import Any

from ninelives.eval import RESULTS_DIR, evaluate, positive_int
from ninelives.measure_reported_car import GRAVITY_M_S2, RUN_FIELDS, verdict
from ninelives.sim_config import AIR_MODELS, SimInputs
from ninelives_sim import nozzle_names

log = logging.getLogger(__name__)

OUT_PATH = RESULTS_DIR / "air_model.json"
CAR = "reported"
EPISODES = 1000
PHYSICS_HZ = 120
# High enough that no burn reaches the ground.
START_HEIGHT_M = 500.0
# A burn that never fell to its end would stop here.
MAX_BURN_S = 20.0
# A thrust history keeps one value in this many physics steps: 0.1 s apart.
SAMPLE_STEPS = 12
# Shares of the full thrust: still full, half gone, and as good as nothing.
FULL_SHARE = 0.99
HALF_SHARE = 0.5
END_SHARE = 0.01
LIFT = ("L_FL", "L_FR", "L_RL", "L_RR")
REAR = ("B_L", "B_R")
# Each burn's nozzles and what is known about firing them.
BURNS = {
    "lift": (LIFT, "80 kN at the corners is our estimate"),
    "rear": (REAR, "80 kN from four rear thrusters is reported (S1, S2; S4, S7)"),
    "lift_and_rear": (
        LIFT + REAR,
        "no source says the corner and rear thrusters can fire together",
    ),
}
# The compared figures of a burn and of PD, and whether a higher value is the better one.
BURN_HIGHER_IS_BETTER = {"half_thrust_s": True, "impulse_n_s": True}
PD_HIGHER_IS_BETTER = {"success_rate": True, "crash_rate": False}


def full_force_n(vehicle: dict[str, Any], nozzles: tuple[str, ...]) -> float:
    """What `nozzles` of a parsed vehicle config push together at full."""
    return sum(n["max_force_n"] for n in vehicle["thrusters"]["nozzles"] if n["name"] in nozzles)


def burn(inputs: SimInputs, nozzles: tuple[str, ...]) -> dict[str, Any]:
    """A full tank spent through `nozzles` held at full, high above the ground."""
    # Imported late: nothing else here needs the C++ build.
    import ninelives_mujoco

    full_n = full_force_n(tomllib.loads(inputs.vehicle_toml), nozzles)
    sim = ninelives_mujoco.Simulator(
        urdf=inputs.urdf,
        vehicle_toml=inputs.vehicle_toml,
        modes_toml=inputs.modes_toml,
        scenarios_toml=inputs.scenarios_toml,
    )
    sim.place((0.0, START_HEIGHT_M, 0.0))
    throttles = [1.0 if name in nozzles else 0.0 for name in nozzle_names()]
    thrust_n: list[float] = []
    for _ in range(int(MAX_BURN_S * PHYSICS_HZ)):
        sim.step(throttles)
        thrust_n.append(sum(sim.sample().thrust_n))
        if thrust_n[-1] < END_SHARE * full_n:
            break

    def last_at_least_s(share: float) -> float:
        """When the thrust last was at least `share` of full."""
        steps = [step for step, push in enumerate(thrust_n, 1) if push >= share * full_n]
        return steps[-1] / PHYSICS_HZ if steps else 0.0

    return {
        "full_thrust_s": sum(push >= FULL_SHARE * full_n for push in thrust_n) / PHYSICS_HZ,
        "half_thrust_s": last_at_least_s(HALF_SHARE),
        "end_s": last_at_least_s(END_SHARE),
        "impulse_n_s": sum(thrust_n) / PHYSICS_HZ,
        "gas_used_kg": sim.air_used_kg,
        "gas_left_kg": sim.air_kg,
        "thrust_n_every_0_1_s": [round(push) for push in thrust_n[::SAMPLE_STEPS]],
    }


def compare_figures(
    by_model: dict[str, dict[str, Any]], higher_is_better: dict[str, bool]
) -> dict[str, str]:
    return {
        figure: verdict(by_model["pressure"][figure], by_model["constant"][figure], higher)
        for figure, higher in higher_is_better.items()
    }


def measure_burn(name: str) -> dict[str, Any]:
    """The burn `name` of `BURNS` with each air model."""
    nozzles, source = BURNS[name]
    models = {air: burn(SimInputs.read(CAR, air), nozzles) for air in AIR_MODELS}
    return {
        "nozzles": list(nozzles),
        "source": source,
        "models": models,
        "pressure_vs_constant": compare_figures(models, BURN_HIGHER_IS_BETTER),
    }


def measure_pd(episodes: int) -> dict[str, Any]:
    """PD on Stage A with each air model. PD's gains are the same for both."""
    models = {}
    for air in AIR_MODELS:
        report = evaluate("pd", "A", "realistic", episodes, 0, simulator="mujoco", car=CAR, air=air)
        summary = report["summary"]
        models[air] = {
            "episodes": summary["episodes"],
            "success_rate": summary["success_rate"],
            "crash_rate": summary["crash_rate"],
            "air_per_save_kg": summary["air_per_save_kg"],
            **{field: report[field] for field in RUN_FIELDS},
        }
    return {
        "stage": "A",
        "mode": "realistic",
        "first_seed": 0,
        "models": models,
        "pressure_vs_constant": compare_figures(models, PD_HIGHER_IS_BETTER),
    }


def weights() -> dict[str, float]:
    """The car's weight with and without its gas, and its full lift over each."""
    inputs = SimInputs.read(CAR, "pressure")
    vehicle = tomllib.loads(inputs.vehicle_toml)
    dry_kg = vehicle["chassis"]["dry_mass_kg"]
    full_kg = dry_kg + tomllib.loads(inputs.modes_toml)["realistic"]["tank_capacity_kg"]
    lift_n = full_force_n(vehicle, LIFT)
    return {
        "dry_mass_kg": dry_kg,
        "full_mass_kg": full_kg,
        "lift_thrust_to_weight_dry": lift_n / (dry_kg * GRAVITY_M_S2),
        "lift_thrust_to_weight_full": lift_n / (full_kg * GRAVITY_M_S2),
    }


def measure(episodes: int) -> dict[str, Any]:
    """The whole comparison, as written to results/air_model.json."""
    return {
        "car": CAR,
        "weights": weights(),
        "burn_start_height_m": START_HEIGHT_M,
        "burns": {name: measure_burn(name) for name in BURNS},
        "pd": measure_pd(episodes),
    }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Compare the two air models.")
    parser.add_argument("--episodes", type=positive_int, default=EPISODES, help="seeds from 0")
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    comparison = measure(args.episodes)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(comparison, indent=2) + "\n", encoding="utf-8")
    log.info(f"wrote {args.out}")


if __name__ == "__main__":
    main()

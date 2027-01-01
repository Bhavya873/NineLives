"""The rare situations and run facts of a MuJoCo eval (docs/run-analysis.md): switching a
feature off on purpose takes its situation's count to 0, and the closing speed is the one
worked out from the car's motion. Skipped without the C++ build (CONTRIBUTING.md); CI runs
it in the MuJoCo job."""

import json
import math
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import SimInputs, load_sim_config
from ninelives.toml_edit import set_toml_value
from ninelives_sim import MujocoEval, situation_names

pytest.importorskip("ninelives_mujoco")

from ninelives.mujoco_batch import MujocoCars, run_mujoco_eval  # noqa: E402

CARS = 60
INPUTS = SimInputs.read("reported")


def edited(inputs: SimInputs, field: str, values: dict[str, Any]) -> SimInputs:
    """`inputs` with values of one of its TOML texts changed."""
    text = getattr(inputs, field)
    for path, value in values.items():
        text = set_toml_value(text, path, value)
    return replace(inputs, **{field: text})


def report_of(
    controller: str, stage: str, inputs: SimInputs, randomize: bool = False
) -> dict[str, Any]:
    config = load_sim_config("realistic", stage, randomize, inputs=inputs)
    policy = DEFAULT_POLICY_PATH.read_text() if controller == "hybrid" else None
    text = run_mujoco_eval(controller, config, CARS, 0, policy, threads=2, urdf=inputs.urdf)
    return json.loads(text)


def cases(report: dict[str, Any], situation: str) -> int:
    return report["summary"]["situations"][situation]["cases"]


def test_switching_off_the_hybrids_ai_leaves_no_switch_in_a_spin():
    off = edited(INPUTS, "controllers_toml", {"hybrid.enter_tilt_deg": 180.0})

    assert cases(report_of("hybrid", "F", INPUTS), "ai_pd_switch_in_spin") > 0
    assert cases(report_of("hybrid", "F", off), "ai_pd_switch_in_spin") == 0


def test_switching_off_the_shoves_leaves_no_late_shove():
    forces = {"outside_forces.strength": 1.0, "outside_forces.wind": False}
    on = edited(INPUTS, "scenarios_toml", forces)
    off = edited(on, "scenarios_toml", {"outside_forces.shoves": False})

    assert cases(report_of("pd", "A", on), "shove_before_landing") > 0
    assert cases(report_of("pd", "A", off), "shove_before_landing") == 0


def test_switching_off_stuck_nozzles_leaves_no_stuck_lift_nozzle():
    on = edited(INPUTS, "scenarios_toml", {"randomization.stuck_nozzle_probability": 1.0})
    off = edited(on, "scenarios_toml", {"randomization.vary.stuck_nozzle": False})

    assert cases(report_of("pd", "A", on, randomize=True), "stuck_lift_nozzle") > 0
    assert cases(report_of("pd", "A", off, randomize=True), "stuck_lift_nozzle") == 0


def test_switching_off_the_limited_tank_leaves_no_low_air():
    on = edited(INPUTS, "modes_toml", {"realistic.tank_capacity_kg": 40.0})
    off = edited(on, "modes_toml", {"realistic.unlimited_air": True})

    assert cases(report_of("pd", "A", on), "low_air_in_flight") > 0
    unlimited = report_of("pd", "A", off)
    assert cases(unlimited, "low_air_in_flight") == 0
    assert {run["situations"]["low_air_in_flight"] for run in unlimited["run_facts"]} == {None}


def test_switching_off_the_kick_plate_leaves_no_take_off_before_landing():
    none = [0.0, 0.0]
    off = edited(
        INPUTS, "scenarios_toml", {"stage_f.strength": none, "widening.stage_f.strength": none}
    )

    assert cases(report_of("pd", "F", INPUTS), "take_off_before_landing") > 0
    assert cases(report_of("pd", "F", off), "take_off_before_landing") == 0


def test_the_counts_and_rates_are_those_of_the_runs_listed():
    report = report_of("hybrid", "F", INPUTS)

    assert [run["seed"] for run in report["run_facts"]] == list(range(CARS))
    for name in situation_names():
        met = [
            row["success"]
            for row, run in zip(report["episodes"], report["run_facts"], strict=True)
            if run["situations"][name]
        ]
        count = report["summary"]["situations"][name]
        assert count == {"cases": len(met), "success_rate": "too few to say"}


def test_pd_never_switches_and_a_run_that_never_landed_has_no_landing_situations():
    report = report_of("pd", "F", INPUTS)

    assert {run["situations"]["ai_pd_switch_in_spin"] for run in report["run_facts"]} == {None}
    for run in report["run_facts"]:
        landed = run["landing_step"] is not None
        assert (run["situations"]["two_wheels_first"] is not None) == landed
        assert (run["situations"]["shove_before_landing"] is not None) == landed


def test_an_upside_down_drop_closes_at_the_speed_it_was_falling():
    start = [0.0, 3.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, -8.0, 0.0, 0.0, 0.0, 0.0]
    config = load_sim_config(car="reported")
    flights = MujocoEval("off", config, 1, 0, starts=np.array([start], np.float32))
    cars = MujocoCars(1, config, threads=1, urdf=INPUTS.urdf)
    cars.place(flights)

    cars.fly(flights)

    (run,) = json.loads(flights.report())["run_facts"]
    (row,) = json.loads(flights.report())["episodes"]
    assert row["crash_cause"] == "hard_impact"
    # The fall speed at the landing, plus at most one step of gravity.
    assert run["closing_speed_m_s"] == pytest.approx(row["touchdown_fall_m_s"], abs=0.1)
    assert run["closing_speed_m_s"] > math.sqrt(8.0**2)
    assert run["situations"]["tilt_past_150"] is True
    assert run["situations"]["two_wheels_first"] is False

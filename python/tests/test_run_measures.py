"""Each run measure against a recording made up by hand, with the answers worked out here
(docs/run-analysis.md)."""

import math

import pytest

from ninelives.run_measures import (
    NOZZLES,
    CarFacts,
    car_facts,
    flown_inputs,
    measure_run,
)
from ninelives.sim_config import SimInputs, load_sim_config
from ninelives_sim import nozzle_names

L_FL, L_FR, L_RR, S_RL, B_L = (
    NOZZLES.index(name) for name in ("L_FL", "L_FR", "L_RR", "S_RL", "B_L")
)
# A 100 kg tank, every nozzle but S_RL, full lift less gravity 10 m/s², survives 6 m/s.
FACTS = CarFacts(
    tank_capacity_kg=100.0,
    has_nozzle=tuple(name != "S_RL" for name in nozzle_names()),
    braking_m_s2=10.0,
    upset_tilt_deg=60.0,
    save_tilt_deg=15.0,
    safe_speed_m_s=6.0,
)
LANDING_STEP = 7


def attitude(yaw_deg: float = 0.0, roll_deg: float = 0.0) -> dict[str, float]:
    """A yaw about world up, then a roll about the nose."""
    yaw, roll = math.radians(yaw_deg) / 2, math.radians(roll_deg) / 2
    return {
        "rotation_x": math.cos(yaw) * math.sin(roll),
        "rotation_y": math.sin(yaw) * math.cos(roll),
        "rotation_z": -math.sin(yaw) * math.sin(roll),
        "rotation_w": math.cos(yaw) * math.cos(roll),
    }


def nozzles(**values: float) -> list[float]:
    return [values.get(name, 0.0) for name in NOZZLES]


def row(
    height_m: float = 1.0,
    rise_m_s: float = 0.0,
    air_kg: float = 90.0,
    wheels: int = 0,
    contacts: list | None = None,
    command: list[float] | None = None,
    valve: list[float] | None = None,
    thrust: list[float] | None = None,
    gate: float = 1.0,
    ai: bool = False,
    **turned: float,
) -> dict:
    return {
        "position_y_m": height_m,
        "linear_velocity_y_m_s": rise_m_s,
        **attitude(**turned),
        "air_kg": air_kg,
        "thrust_gate": gate,
        "wheel_contact": [index < wheels for index in range(4)],
        "contacts": contacts or [],
        "valve_command": command or nozzles(),
        "valve_opening": valve or nozzles(),
        "thrust_n": thrust or nozzles(),
        "ai_in_control": ai,
    }


def body_contact(force_x_n: float, force_y_n: float, distance_m: float = 0.0, part: int = 0):
    return {
        "part": part,
        "force_x_n": force_x_n,
        "force_y_n": force_y_n,
        "force_z_n": 0.0,
        "distance_m": distance_m,
    }


def jump() -> list[dict]:
    """Two steps on the wheels, four in the air and the landing on step 7."""
    return [
        row(wheels=4),
        row(wheels=1),
        # The take-off: nose along +X, rising.
        row(2.0, 5.0, air_kg=80.0, command=nozzles(L_FL=1.0)),
        row(
            3.0,
            -4.0,
            air_kg=60.0,
            roll_deg=90.0,
            command=nozzles(L_FL=1.0, L_FR=1.0, S_RL=1.0),
            # B_L is open and does not push; S_RL is not on the car; L_RR has no air.
            valve=nozzles(B_L=0.9, S_RL=0.9, L_FL=0.9),
            thrust=nozzles(L_FL=100.0),
        ),
        row(2.0, -16.0, air_kg=50.0, roll_deg=30.0, ai=True),
        row(1.5, -8.0, air_kg=40.0, yaw_deg=90.0, valve=nozzles(L_RR=0.9), gate=0.0),
        row(
            1.4,
            0.0,
            wheels=2,
            yaw_deg=90.0,
            contacts=[body_contact(300.0, 400.0), body_contact(60.0, 80.0, part=2)],
        ),
    ]


def test_the_heading_error_is_from_the_take_off_to_the_landing():
    measured = measure_run(jump(), FACTS, LANDING_STEP, hybrid=False)

    assert measured["heading_error_at_landing_deg"] == pytest.approx(90.0)


def test_the_time_to_upright_runs_from_past_60_degrees_to_under_15():
    measured = measure_run(jump(), FACTS, LANDING_STEP, hybrid=False)

    # Tipped on step 4, 30 degrees on step 5, upright on step 6.
    assert measured["time_to_upright_s"] == pytest.approx(2 / 120)


def test_air_and_thruster_shares_count_the_four_flight_steps():
    measured = measure_run(jump(), FACTS, LANDING_STEP, hybrid=False)

    assert measured["lowest_air_share_in_flight"] == pytest.approx(0.4)
    shares = dict(zip(NOZZLES, measured["share_at_limit"], strict=True))
    assert (shares["L_FL"], shares["L_FR"], shares["B_R"]) == (0.5, 0.25, 0.0)
    assert shares["S_RL"] is None


def test_the_switches_the_hardest_force_and_the_dead_nozzle():
    measured = measure_run(jump(), FACTS, LANDING_STEP, hybrid=True)

    assert measured["ai_pd_switches"] == 2
    assert measured["hardest_contact_force_n"] == pytest.approx(500.0)
    assert measured["dead_nozzles"] == ["B_L"]


def test_the_braking_spare_is_the_worst_state_of_the_last_flight():
    measured = measure_run(jump(), FACTS, LANDING_STEP, hybrid=False)

    # Falling at 16 m/s with 0.5 m left: 0.5 - (16² - 6²) / (2 * 10). The landing's height
    # is 1.5, as the landing step began.
    assert measured["braking_spare_m"] == pytest.approx(-10.5)


def test_below_the_landing_height_while_rising_is_not_late():
    samples = [row(wheels=4), row(0.2, 5.0), row(3.0, 0.0), row(1.0, 0.0, wheels=4)]

    measured = measure_run(samples, FACTS, landing_step=4, hybrid=False)

    # Nothing is left to fall at the first state: only the 6 m/s the car survives.
    assert measured["braking_spare_m"] == pytest.approx(36 / 20)


def test_a_body_contact_over_5_mm_away_is_still_flight():
    near, far = (body_contact(0.0, 0.0, distance_m) for distance_m in (0.004, 0.006))
    samples = [row(air_kg=20.0, contacts=[near]), row(air_kg=30.0, contacts=[far])]

    measured = measure_run(samples, FACTS, landing_step=None, hybrid=False)

    assert measured["lowest_air_share_in_flight"] == pytest.approx(0.3)


def test_what_did_not_happen_is_not_measured():
    parked = [row(wheels=4), row(wheels=4)]

    measured = measure_run(parked, FACTS, landing_step=None, hybrid=False)

    assert measured == {
        "heading_error_at_landing_deg": None,
        "time_to_upright_s": None,
        "lowest_air_share_in_flight": None,
        "share_at_limit": None,
        "ai_pd_switches": None,
        "hardest_contact_force_n": None,
        "braking_spare_m": None,
        "dead_nozzles": [],
    }


def test_a_drop_has_no_take_off_and_a_car_left_tipped_never_got_upright():
    drop = [row(roll_deg=90.0), row(roll_deg=40.0), row(wheels=4, roll_deg=40.0)]

    measured = measure_run(drop, FACTS, landing_step=3, hybrid=False)

    assert measured["heading_error_at_landing_deg"] is None
    assert measured["time_to_upright_s"] is None


def test_without_the_cars_files_only_what_the_recording_says_alone_is_measured():
    measured = measure_run(jump(), None, LANDING_STEP, hybrid=True)

    assert {name for name, value in measured.items() if value is not None} == {
        "heading_error_at_landing_deg",
        "ai_pd_switches",
        "hardest_contact_force_n",
    }


def test_the_reported_cars_facts_come_from_its_files_or_the_runs_draw():
    inputs = SimInputs.read("reported")

    plain = car_facts(inputs, "realistic")
    drawn = car_facts(
        inputs,
        "realistic",
        {
            "mass_kg": 2000.0,
            "max_force_n": dict.fromkeys(NOZZLES, 30_000.0) | {"L_FL": 0.0},
            "thrust_scale": 2.0,
            "unlimited_air": True,
        },
    )

    assert plain.tank_capacity_kg == 250.0
    assert plain.braking_m_s2 == pytest.approx(4 * 20_000 / 1700 - 9.81)
    assert [name for name, has in zip(NOZZLES, plain.has_nozzle, strict=True) if not has] == [
        "S_RL",
        "S_RR",
    ]
    assert drawn.tank_capacity_kg is None
    assert drawn.braking_m_s2 == pytest.approx(3 * 30_000 * 2 / 2000 - 9.81)
    assert drawn.has_nozzle == plain.has_nozzle


def test_files_that_changed_since_the_runs_flew_are_not_used():
    from ninelives.provenance import provenance

    flown = provenance(load_sim_config(car="reported"), None)["physics_hash"]

    assert flown_inputs("reported", flown).car == "reported"
    assert flown_inputs("reported", "0" * 16) is None

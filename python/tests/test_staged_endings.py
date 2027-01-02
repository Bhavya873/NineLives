"""Flies the staged endings of `staged_endings.py` and checks the judge's verdict on each,
the clean landing verdict, and that the run reached the state the ending names. Skipped
without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import numpy as np
import pytest
from staged_endings import ENDINGS

from ninelives.clean_landing import is_clean, load_limits
from ninelives_sim import nozzle_names

pytest.importorskip("ninelives_mujoco")

from staged_flights import COMMAND, Flight, fly, time_limit_s, verdict  # noqa: E402


def lands_on_wheels(flight: Flight) -> bool:
    wheels = flight.field("wheel_contact")
    return not wheels[0].any() and wheels[-1].all() and not flight.field("contact_count").any()


def one_wheel_first(flight: Flight) -> bool:
    wheels = flight.field("wheel_contact").sum(axis=1)
    return wheels[np.argmax(wheels > 0)] == 1


def body_corner_first(flight: Flight, fall_m_s: float) -> bool:
    """The first touch is one front corner of the body, at `fall_m_s`, before any wheel."""
    step = flight.first_touch()
    points = flight.touching_contacts(step)
    return (
        not flight.field("wheel_contact")[: step + 1].any()
        and abs(flight.fall_at_first_touch_m_s() - fall_m_s) < 0.1
        and (points[:, 0] > 0).all()
        and len({bool(z > 0) for z in points[:, 2]}) == 1
    )


def roof_first(flight: Flight, max_fall_m_s: float) -> bool:
    step = flight.first_touch()
    on_roof = flight.touching_contacts(step)[:, 4].all()
    upside_down = flight.tilt_deg()[step] > 170
    return on_roof and upside_down and flight.fall_at_first_touch_m_s() < max_fall_m_s


def turned(flight: Flight, yaw_deg: float) -> bool:
    error_deg = flight.result["landing_heading_error_deg"]
    return error_deg is not None and abs(error_deg - yaw_deg) < 0.1


def held_off(flight: Flight) -> bool:
    """The interlock cuts what the controller asks for, once the car is read as parked."""
    return (
        not flight.commands[:, COMMAND["throttles"]].any()
        and flight.field("air_used_kg")[-1, 0] == 0
    )


def held_up_by_thrust(flight: Flight) -> bool:
    """Three wheels down while the front left nozzle really fires, once it is asked."""
    front_left = COMMAND["throttles"].start + nozzle_names().index("L_FL")
    three_down = (flight.field("wheel_contact").sum(axis=1) == 3).all()
    return three_down and (flight.commands[2:, front_left] > 0).all()


def on_side_throughout(flight: Flight) -> bool:
    tilt = flight.tilt_deg()
    return ((tilt > 80) & (tilt < 100)).all()


# For each ending, whether its flight reached the state the ending names.
REACHED = {
    "level_1_m_drop": lands_on_wheels,
    "springs_bottom_out": lambda f: f.result["hard_landings"] == 1,
    "body_corner_at_5_9_m_s": lambda f: body_corner_first(f, 5.9),
    "underbody_scrape_at_3_5_m_s": lambda f: "Scrape" in f.events and "Crash" not in f.events,
    "one_wheel_corner_first": one_wheel_first,
    "hold_starts_1_05_s_before_the_limit": lambda f: f.result["duration_s"] > 7.9,
    "hold_broken_once_then_held": lambda f: f.result["duration_s"] > 2.5,
    "empty_tank_level_drop": lambda f: (
        lands_on_wheels(f)
        and not f.field("air_kg")[: np.argmax(f.field("wheel_contact").any(axis=1))].any()
    ),
    "parked_asking_for_thrust": held_off,
    "stage_a_lands_turned_31_degrees": lambda f: turned(f, 31),
    "past_100_degrees_for_1_9_s": lambda f: f.result["peak_tilt_deg"] > 100,
    "stage_f_lands_turned_29_degrees": lambda f: turned(f, 29),
    "body_corner_at_6_1_m_s": lambda f: body_corner_first(f, 6.1),
    "underbody_hit_at_6_1_m_s": lambda f: "Crash" in f.events and "Scrape" not in f.events,
    "one_body_corner_first_fast": lambda f: body_corner_first(f, 9.0),
    "slow_touch_on_the_roof": lambda f: roof_first(f, 1.5),
    "stays_on_its_side": on_side_throughout,
    "past_100_degrees_for_2_1_s": lambda f: 2.0 < f.result["duration_s"] < 2.1,
    "one_wheel_held_up_by_thrust": held_up_by_thrust,
    "hold_broken_once_with_under_1_s_left": lambda f: not f.field("wheel_contact")[864].all(),
    "hold_starts_0_95_s_before_the_limit": lambda f: f.field("wheel_contact")[-1].all(),
    "spinning_on_its_wheels_thrusters_firing": lambda f: f.commands[2:, COMMAND["throttles"]].all(),
    "empty_tank_lands_on_the_roof": lambda f: roof_first(f, 6.0) and not f.field("air_kg").any(),
    "stage_f_lands_turned_31_degrees": lambda f: turned(f, 31),
}


def test_there_are_12_endings_that_must_pass_and_12_that_must_fail():
    passing = [ending for ending in ENDINGS if ending.verdict == "success"]

    assert len(passing) == 12
    assert len(ENDINGS) == 24
    assert {ending.name for ending in ENDINGS} == set(REACHED)


@pytest.mark.parametrize("ending", ENDINGS, ids=[f"{e.rule}-{e.name}" for e in ENDINGS])
def test_the_judge_gives_the_staged_ending_its_verdict(ending):
    flight = fly(ending)

    assert REACHED[ending.name](flight), f"the state was not reached: {flight.result}"
    assert verdict(flight.result, time_limit_s(ending.stage)) == ending.verdict, flight.result


@pytest.mark.parametrize(
    "ending",
    [e for e in ENDINGS if e.source == "scripted"],
    ids=[e.name for e in ENDINGS if e.source == "scripted"],
)
def test_a_hand_made_ending_reports_no_spin_its_rows_do_not_hold(ending):
    # No row spins before a touch, so any spin at touchdown would be the random start's.
    assert fly(ending).result["touchdown_spin_rad_s"] in (None, 0.0)


@pytest.mark.parametrize("ending", ENDINGS, ids=[e.name for e in ENDINGS])
def test_the_staged_ending_gets_its_clean_landing_verdict(ending):
    flight = fly(ending)

    assert REACHED[ending.name](flight), f"the state was not reached: {flight.result}"
    assert is_clean(flight.result, load_limits()) is ending.clean, flight.result

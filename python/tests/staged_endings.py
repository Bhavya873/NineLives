"""The 24 staged endings and the verdict each must get, written from the rules (SPEC §7.9
and §9.5) before any of them was run. Data only; `test_staged_endings.py` flies them.

The clean verdicts were written the same way, from the limits of configs/clean_landing.toml.

A verdict is never changed to fit a run: a wrong verdict means a wrong rule. A setup that
misses the state it names may be corrected, in its own commit.

`setup` of a "physics" ending is the car's start in MuJoCo (angles in degrees, pitch
positive nose up, `height_m` of the centre of mass or `gap_m` under the lowest point of the
body, `fall_m_s` downward). A "scripted" ending feeds the rules hand-made rows: each phase
holds one state until `until_s`, and the last one holds to the end.
"""

from typing import Any, NamedTuple


class Ending(NamedTuple):
    name: str
    stage: str
    rule: str
    source: str
    setup: Any
    # "success", or why the episode must not succeed: a crash cause, "timed_out" or
    # "bad_landing".
    verdict: str
    # Whether it is a clean landing (configs/clean_landing.toml).
    clean: bool
    title: str


class Phase(NamedTuple):
    until_s: float
    state: dict[str, Any]


# Past every stage's time limit.
END_S = 60.0
# In the air, level and still, high enough that the thruster interlock is open.
AIR = {"wheels": 0, "height_m": 3.0}
# Level and at rest on all four wheels.
PARKED = {"wheels": 4}


def then_parked(*phases: Phase) -> tuple[Phase, ...]:
    return (*phases, Phase(END_S, PARKED))


def jump_and_land_turned(yaw_deg: float) -> tuple[Phase, ...]:
    """Takes off from the wheels, flies long enough to be an upset, lands turned."""
    return (
        Phase(0.2, PARKED),
        Phase(1.0, AIR),
        Phase(END_S, {**PARKED, "yaw_deg": yaw_deg}),
    )


def body_hit(fall_m_s: float, point: str) -> tuple[Phase, ...]:
    """Falls, touches the ground with one body point at `fall_m_s`, then is parked."""
    return then_parked(
        Phase(0.5, AIR),
        Phase(0.5 + 1 / 120, {"wheels": 0, "contact": point, "fall_m_s": fall_m_s}),
    )


ENDINGS = (
    Ending(
        "level_1_m_drop",
        "A",
        "success_after_hold_and_quiet",
        "physics",
        {"height_m": 1.0},
        "success",
        True,
        "Level drop from 1 m",
    ),
    Ending(
        "springs_bottom_out",
        "A",
        "hard_landing_is_not_a_crash",
        "physics",
        {"height_m": 3.1},
        "success",
        False,
        "Drop from 3.1 m that bottoms out the springs",
    ),
    Ending(
        "body_corner_at_5_9_m_s",
        "A",
        "impact_under_crash_speed",
        "physics",
        {"pitch_deg": -50, "roll_deg": 5, "gap_m": 0.01, "fall_m_s": 5.9},
        "success",
        False,
        "Body corner first at 5.9 m/s",
    ),
    Ending(
        "underbody_scrape_at_3_5_m_s",
        "A",
        "scrape_is_not_a_crash",
        "scripted",
        body_hit(3.5, "underbody"),
        "success",
        False,
        "Underbody scrape at 3.5 m/s",
    ),
    Ending(
        "one_wheel_corner_first",
        "A",
        "success_after_hold_and_quiet",
        "physics",
        {"pitch_deg": -5, "roll_deg": 8, "height_m": 1.2},
        "success",
        True,
        "One wheel down first",
    ),
    Ending(
        "hold_starts_1_05_s_before_the_limit",
        "A",
        "one_second_hold_inside_time_limit",
        "scripted",
        then_parked(Phase(6.95, AIR)),
        "success",
        True,
        "Hold begins 1.05 s before time runs out",
    ),
    Ending(
        "hold_broken_once_then_held",
        "A",
        "one_second_hold_restarts",
        "scripted",
        then_parked(
            Phase(1.0, AIR),
            Phase(1.5, PARKED),
            Phase(1.5 + 1 / 120, {"wheels": 3}),
        ),
        "success",
        True,
        "Hold broken once, then kept",
    ),
    Ending(
        "empty_tank_level_drop",
        "A",
        "success_needs_no_air",
        "physics",
        {"height_m": 1.0, "air_kg": 0.0},
        "success",
        True,
        "Level drop with an empty tank",
    ),
    Ending(
        "parked_asking_for_thrust",
        "A",
        "interlock_counts_as_quiet",
        "physics",
        {"height_m": 0.6, "throttle": 0.5},
        "success",
        True,
        "Parked and asking for thrust",
    ),
    Ending(
        "stage_a_lands_turned_31_degrees",
        "A",
        "stage_a_has_no_heading_rule",
        "scripted",
        jump_and_land_turned(31),
        "success",
        False,
        "Stage A jump landed 31° off its heading",
    ),
    Ending(
        "past_100_degrees_for_1_9_s",
        "B",
        "stuck_only_after_2_s",
        "scripted",
        then_parked(Phase(1.9, {"wheels": 0, "height_m": 3.0, "roll_deg": 105})),
        "success",
        True,
        "Rolled past 100° for 1.9 s, then parked",
    ),
    Ending(
        "stage_f_lands_turned_29_degrees",
        "F",
        "heading_under_30_degrees",
        "scripted",
        jump_and_land_turned(29),
        "success",
        True,
        "Stage F jump landed 29° off its heading",
    ),
    Ending(
        "body_corner_at_6_1_m_s",
        "A",
        "impact_over_crash_speed",
        "physics",
        {"pitch_deg": -50, "roll_deg": 5, "gap_m": 0.01, "fall_m_s": 6.1},
        "hard_impact",
        False,
        "Body corner first at 6.1 m/s",
    ),
    Ending(
        "underbody_hit_at_6_1_m_s",
        "A",
        "impact_over_crash_speed",
        "scripted",
        body_hit(6.1, "underbody"),
        "hard_impact",
        False,
        "Underbody hit at 6.1 m/s",
    ),
    Ending(
        "one_body_corner_first_fast",
        "A",
        "impact_over_crash_speed",
        "physics",
        {"pitch_deg": -50, "roll_deg": 20, "gap_m": 0.01, "fall_m_s": 9.0},
        "hard_impact",
        False,
        "Body corner first at 9 m/s",
    ),
    Ending(
        "slow_touch_on_the_roof",
        "A",
        "roof_touch_upside_down",
        "physics",
        {"roll_deg": 180, "gap_m": 0.01, "fall_m_s": 1.0},
        "upside_down",
        False,
        "Slow touch on the roof",
    ),
    Ending(
        "stays_on_its_side",
        "B",
        "time_limit",
        "physics",
        {"roll_deg": 90, "gap_m": 0.01},
        "timed_out",
        False,
        "Stays on its side",
    ),
    Ending(
        "past_100_degrees_for_2_1_s",
        "A",
        "stuck_only_after_2_s",
        "scripted",
        then_parked(Phase(2.1, {"wheels": 0, "height_m": 3.0, "roll_deg": 105})),
        "stuck",
        False,
        "Rolled past 100° for 2.1 s",
    ),
    Ending(
        "one_wheel_held_up_by_thrust",
        "A",
        "success_needs_four_wheels",
        "scripted",
        # Rolled past the interlock's 25 degrees, or the thrust is cut.
        (Phase(END_S, {"wheels": 3, "roll_deg": 30, "throttle_nozzle": "L_FL"}),),
        "timed_out",
        False,
        "One wheel held up by thrust",
    ),
    Ending(
        "hold_broken_once_with_under_1_s_left",
        "A",
        "one_second_hold_restarts",
        "scripted",
        then_parked(
            Phase(6.5, AIR),
            Phase(7.2, PARKED),
            Phase(7.2 + 1 / 120, {"wheels": 3}),
        ),
        "timed_out",
        False,
        "Hold broken with under 1 s left",
    ),
    Ending(
        "hold_starts_0_95_s_before_the_limit",
        "A",
        "one_second_hold_inside_time_limit",
        "scripted",
        then_parked(Phase(7.05, AIR)),
        "timed_out",
        False,
        "Hold begins 0.95 s before time runs out",
    ),
    Ending(
        "spinning_on_its_wheels_thrusters_firing",
        "A",
        "success_needs_quiet_throttles",
        "scripted",
        (Phase(END_S, {"wheels": 4, "yaw_rate_rad_s": 3.0, "throttle": 1.0}),),
        "timed_out",
        False,
        "Spinning on its wheels, thrusters on",
    ),
    Ending(
        "empty_tank_lands_on_the_roof",
        "A",
        "roof_touch_upside_down",
        "physics",
        {"roll_deg": 180, "height_m": 1.5, "air_kg": 0.0},
        "upside_down",
        False,
        "Empty tank, lands on the roof",
    ),
    Ending(
        "stage_f_lands_turned_31_degrees",
        "F",
        "heading_under_30_degrees",
        "scripted",
        jump_and_land_turned(31),
        "bad_landing",
        False,
        "Stage F jump landed 31° off its heading",
    ),
)

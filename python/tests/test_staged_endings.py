"""Flies the staged endings of `staged_endings.py` and checks the judge's verdict on each,
and that the run reached the state the ending names. Skipped without the C++ build
(CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import json
import math
import tomllib
from dataclasses import dataclass

import numpy as np
import pytest
from staged_endings import ENDINGS, Ending

from ninelives.sim_config import CONFIGS_DIR, load_sim_config
from ninelives_sim import (
    MujocoEpisodes,
    MujocoEval,
    mujoco_command_fields,
    mujoco_row_fields,
    nozzle_names,
)

pytest.importorskip("ninelives_mujoco")

from ninelives.mujoco_batch import MujocoCars  # noqa: E402

STEPS_PER_S = 120
# The plain car at rest (ADR-004), its full tank, and configs/approach.toml's and the
# contact reader's touching distance.
REST_HEIGHT_M = 0.59
FULL_TANK_KG = 260.0
TOUCH_DISTANCE_M = 0.005
# Where a scripted contact is, from the car's centre, in the body frame.
CONTACT_POINTS_M = {"underbody": (0.0, -0.45, 0.0)}
# The column of a placement that holds the air in the tank.
PLACEMENT_AIR = 13


def layout_slices(fields: list[tuple[str, int]]) -> dict[str, slice]:
    ends = np.cumsum([width for _, width in fields])
    return {name: slice(end - width, end) for (name, width), end in zip(fields, ends, strict=True)}


ROW = layout_slices(mujoco_row_fields())
COMMAND = layout_slices(mujoco_command_fields())
ROW_LENGTH = sum(width for _, width in mujoco_row_fields())


@dataclass
class Flight:
    """What one ending's episode did: its result row, each physics step's state row and
    command, and the events (only an eval episode reports them)."""

    result: dict
    rows: np.ndarray
    commands: np.ndarray
    events: list[str]

    def field(self, name: str) -> np.ndarray:
        return self.rows[:, ROW[name]]

    def tilt_deg(self) -> np.ndarray:
        x, _, z, _ = self.field("rotation_xyzw").T
        return np.degrees(np.arccos(np.clip(1 - 2 * (x * x + z * z), -1, 1)))

    def touching_contacts(self, step: int) -> np.ndarray:
        """The step's body and roof contacts that the judge counts: n × 9."""
        count = int(self.field("contact_count")[step, 0])
        contacts = self.field("contacts")[step].reshape(-1, 9)[:count]
        return contacts[contacts[:, 3] <= TOUCH_DISTANCE_M]

    def first_touch(self) -> int:
        """The first step on which the body or roof touches."""
        return next(i for i in range(len(self.rows)) if len(self.touching_contacts(i)))

    def fall_at_first_touch_m_s(self) -> float:
        return -self.field("linear_velocity_before_step_m_s")[self.first_touch(), 1]


def quaternion(yaw_deg: float = 0, pitch_deg: float = 0, roll_deg: float = 0) -> np.ndarray:
    """(x, y, z, w) of roll about +X, then pitch about +Z, then yaw about +Y."""

    def about(axis: int, angle_deg: float) -> np.ndarray:
        turn = np.zeros(4)
        turn[axis] = math.sin(math.radians(angle_deg) / 2)
        turn[3] = math.cos(math.radians(angle_deg) / 2)
        return turn

    def times(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        vector = a[3] * b[:3] + b[3] * a[:3] + np.cross(a[:3], b[:3])
        return np.append(vector, a[3] * b[3] - a[:3] @ b[:3])

    return times(times(about(1, yaw_deg), about(2, pitch_deg)), about(0, roll_deg))


def lowest_body_point_m(rotation_xyzw: np.ndarray) -> float:
    """How far the lowest point of the body and roof is below the car's centre."""
    chassis = tomllib.loads((CONFIGS_DIR / "vehicle.toml").read_text())["chassis"]
    half_x, half_y, half_z = chassis["half_extents_m"]
    cut_x, cut_y = chassis["underside_chamfer_m"]
    roof_x, roof_y, roof_z = chassis["roof_half_extents_m"]
    outline = [
        (half_x, -half_y + cut_y, half_z),
        (half_x - cut_x, -half_y, half_z),
        (half_x, half_y, half_z),
        (roof_x, half_y + 2 * roof_y, roof_z),
    ]
    x, y, z, w = rotation_xyzw
    up = np.array([2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)])
    return -min(
        up @ (sx * px, py, sz * pz) for px, py, pz in outline for sx in (-1, 1) for sz in (-1, 1)
    )


def physics_start(setup: dict) -> np.ndarray:
    """One car's start: position, rotation, velocity and spin."""
    rotation = quaternion(pitch_deg=setup.get("pitch_deg", 0), roll_deg=setup.get("roll_deg", 0))
    height_m = setup.get("height_m")
    if height_m is None:
        height_m = lowest_body_point_m(rotation) + setup["gap_m"]
    velocity = (0.0, -setup.get("fall_m_s", 0.0), 0.0)
    return np.array([[0.0, height_m, 0.0, *rotation, *velocity, 0.0, 0.0, 0.0]], np.float32)


def scripted_row(state: dict) -> np.ndarray:
    """One physics row holding `state`."""
    row = np.zeros(ROW_LENGTH, np.float32)
    wheels = state["wheels"]
    height_m = state.get("height_m", REST_HEIGHT_M)
    row[ROW["position_m"]] = (0.0, height_m, 0.0)
    row[ROW["rotation_xyzw"]] = quaternion(
        yaw_deg=state.get("yaw_deg", 0), roll_deg=state.get("roll_deg", 0)
    )
    row[ROW["angular_velocity_rad_s"]] = (0.0, state.get("yaw_rate_rad_s", 0.0), 0.0)
    # The wheels off the ground are the front left first, as `L_FL` lifts it.
    touching = np.arange(4) >= 4 - wheels
    row[ROW["wheel_contact"]] = touching
    row[ROW["suspension_m"]] = 0.05 * touching
    row[ROW["air_kg"]] = FULL_TANK_KG
    if "contact" in state:
        point = np.add((0.0, height_m, 0.0), CONTACT_POINTS_M[state["contact"]])
        row[ROW["linear_velocity_before_step_m_s"]] = (0.0, -state["fall_m_s"], 0.0)
        row[ROW["contact_count"]] = 1
        row[ROW["contacts"]][:9] = (*point, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0)
    return row


def scripted_state(phases: tuple, step: int) -> dict:
    """The state of the physics step numbered `step` (from 1)."""
    return next(phase.state for phase in phases if step <= round(phase.until_s * STEPS_PER_S))


def throttles(ending: Ending) -> np.ndarray | None:
    """The controller's throttles of an ending that asks for thrust."""
    state = ending.setup if ending.source == "physics" else ending.setup[0].state
    if "throttle" in state:
        return np.full(len(nozzle_names()), state["throttle"], np.float32)
    if "throttle_nozzle" in state:
        return np.array([name == state["throttle_nozzle"] for name in nozzle_names()], np.float32)
    return None


def fly_eval(ending: Ending) -> Flight:
    """The ending with the thrusters off, on the eval path."""
    start = physics_start(ending.setup) if ending.source == "physics" else None
    config = load_sim_config(stage=ending.stage)
    episode = MujocoEval("off", config, 1, 0, starts=start)
    cars = None
    if ending.source == "physics":
        cars = MujocoCars(1, config, threads=1)
        placements = list(episode.placements())
        placements[1][0, PLACEMENT_AIR] = ending.setup.get("air_kg", FULL_TANK_KG)
        cars.batch.place(*placements)
    rows, commands, events = [], [], []
    while episode.stepping():
        command, active = episode.begin_physics_step()
        if cars is None:
            row = scripted_row(scripted_state(ending.setup, len(rows) + 1))[None]
        else:
            cars.batch.step(command, active, cars.rows)
            row = cars.rows.copy()
        episode.finish_physics_step(row)
        rows.append(row[0])
        commands.append(command[0])
        events += [event_name(text) for _, text in episode.control_records(active)[1]]
    result = json.loads(episode.report())["episodes"][0]
    return Flight(result, np.array(rows), np.array(commands), events)


def event_name(text: str) -> str:
    """The name of an event, from its JSON."""
    event = json.loads(text)
    return event if isinstance(event, str) else next(iter(event))


def fly_training(ending: Ending, asked: np.ndarray) -> Flight:
    """The ending with the controller asking for `asked`, on the training path, which
    takes the controller's actions. It asks for nothing on the first control step: until
    the first physics row the rules still see the stage's draw, not the setup."""
    config = load_sim_config(stage=ending.stage)
    episodes = MujocoEpisodes(1, config, 0, 1)
    episodes.reset(np.zeros(1, np.uint64))
    placements = list(episodes.placements())
    cars = None
    if ending.source == "physics":
        cars = MujocoCars(1, config, threads=1)
        placements[1][0, :13] = physics_start(ending.setup)[0]
        cars.batch.place(*placements)
    action = np.full((1, len(asked)), -1.0, np.float32)
    rows, commands = [], []
    finished = None
    while finished is None:
        episodes.start_step(action)
        while episodes.stepping():
            command, active = episodes.begin_physics_step()
            if cars is None:
                row = scripted_row(scripted_state(ending.setup, len(rows) + 1))[None]
            else:
                cars.batch.step(command, active, cars.rows)
                row = cars.rows.copy()
            episodes.finish_physics_step(row)
            rows.append(row[0])
            commands.append(command[0])
        finished = episodes.finish_step()[4]["episode"][0]
        action = (2.0 * asked - 1.0)[None]
    return Flight(json.loads(finished), np.array(rows), np.array(commands), [])


def fly(ending: Ending) -> Flight:
    asked = throttles(ending)
    return fly_eval(ending) if asked is None else fly_training(ending, asked)


def verdict(result: dict, time_limit_s: float) -> str:
    if result["success"]:
        return "success"
    if result["crash_cause"] is not None:
        return result["crash_cause"]
    if result["duration_s"] >= time_limit_s - 1 / STEPS_PER_S:
        return "timed_out"
    return "bad_landing"


def time_limit_s(stage: str) -> float:
    scenarios = tomllib.loads((CONFIGS_DIR / "scenarios.toml").read_text())
    if stage == "F":
        return scenarios["stage_f"]["time_limit_s"]
    return scenarios["episode"]["time_limit_s"]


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

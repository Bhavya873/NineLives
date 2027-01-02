"""Flies the staged endings of `staged_endings.py` on MuJoCo: a physics ending on the car,
a scripted one on hand-made rows. Needs the C++ build (CONTRIBUTING.md)."""

import json
import math
import tomllib
from dataclasses import dataclass

import numpy as np
from staged_endings import Ending

from ninelives.mujoco_batch import MujocoCars
from ninelives.sim_config import CONFIGS_DIR, load_sim_config
from ninelives_sim import (
    MujocoEpisodes,
    MujocoEval,
    mujoco_command_fields,
    mujoco_row_fields,
    nozzle_names,
)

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


def eval_start(ending: Ending) -> np.ndarray | None:
    """Where the ending's car starts on the eval path. A scripted one on Stage A or B counts
    its first contact as the touchdown, so it starts level and at rest: the stage's random
    draw would give that touchdown a spin no row holds. Stage F takes no start and waits for
    a flight."""
    if ending.source == "physics":
        return physics_start(ending.setup)
    if ending.stage == "F":
        return None
    return physics_start({"height_m": REST_HEIGHT_M})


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
    config = load_sim_config(stage=ending.stage)
    episode = MujocoEval("off", config, 1, 0, starts=eval_start(ending))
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

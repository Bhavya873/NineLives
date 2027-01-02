"""Flying the starts of one stage and mode on MuJoCo for the save planner: the controllers,
planned throttle tables, and what each car did on the way."""

import json
import math
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from ninelives.mujoco_batch import MujocoCars
from ninelives.sim_config import SimInputs, load_sim_config
from ninelives.train_config import SCENARIO_STAGE
from ninelives_sim import (
    MujocoEval,
    SaveLimit,
    mujoco_command_fields,
    mujoco_row_fields,
    nozzle_names,
    physics_dt_s,
    scenario_verdicts,
)

CONTROL_STEPS_PER_S = 60
PHYSICS_STEPS_PER_CONTROL_STEP = round(1.0 / (CONTROL_STEPS_PER_S * physics_dt_s()))
NOZZLES = len(nozzle_names())
# A touchdown counts after a flight at least this long (vehicle.toml upset_airborne_s).
MIN_FLIGHT_STEPS = round(0.3 / physics_dt_s())


def field_slices(fields: list[tuple[str, int]]) -> dict[str, slice]:
    ends = np.cumsum([width for _, width in fields])
    return {name: slice(end - width, end) for (name, width), end in zip(fields, ends, strict=True)}


ROW = field_slices(mujoco_row_fields())
COMMAND = field_slices(mujoco_command_fields())


def rotate_to_body(rotation_xyzw: np.ndarray, vector: np.ndarray) -> np.ndarray:
    """A world vector in the frame of a body with this unit quaternion."""
    xyz, w = -rotation_xyzw[:3], rotation_xyzw[3]
    twice = 2.0 * np.cross(xyz, vector)
    return vector + w * twice + np.cross(xyz, twice)


class Tracker:
    """Watches a flight and keeps, per car, what says how far it was from landing."""

    def __init__(self, rows: np.ndarray) -> None:
        cars = len(rows)
        self.rows = rows
        self.step = 0
        self.airborne_steps = np.zeros(cars, int)
        # The longest flight so far, and the physics step it began on.
        self.longest_flight_steps = np.zeros(cars, int)
        self.longest_flight_start = np.zeros(cars, int)
        self.wheels_run = np.zeros(cars, int)
        self.longest_wheels_run = np.zeros(cars, int)
        # Tilt (rad), spin (rad/s), fall speed and sideways speed (m/s) at the latest
        # touchdown after a flight; NaN until there is one.
        self.touch = np.full((cars, 4), np.nan)
        self.last_row = np.zeros_like(rows)

    def __call__(self, commands: np.ndarray, active: np.ndarray) -> None:
        rows = self.rows[active]
        cars = np.flatnonzero(active)
        on_wheels = rows[:, ROW["wheel_contact"]]
        all_down = on_wheels.all(axis=1)
        self.wheels_run[cars] = np.where(all_down, self.wheels_run[cars] + 1, 0)
        self.longest_wheels_run[cars] = np.maximum(
            self.longest_wheels_run[cars], self.wheels_run[cars]
        )
        touching = on_wheels.any(axis=1) | (rows[:, ROW["contact_count"]][:, 0] > 0)
        landing = touching & (self.airborne_steps[cars] >= MIN_FLIGHT_STEPS)
        if landing.any():
            self.touch[cars[landing]] = touchdown(rows[landing])
        flying = np.where(touching, 0, self.airborne_steps[cars] + 1)
        self.airborne_steps[cars] = flying
        longer = flying > self.longest_flight_steps[cars]
        self.longest_flight_steps[cars[longer]] = flying[longer]
        self.longest_flight_start[cars[longer]] = self.step + 1 - flying[longer]
        self.last_row[cars] = rows
        self.step += 1


def touchdown(rows: np.ndarray) -> np.ndarray:
    """Tilt, spin, fall speed and sideways speed of each row, on the state its step began."""
    spin = rows[:, ROW["angular_velocity_before_step_rad_s"]]
    velocity = rows[:, ROW["linear_velocity_before_step_m_s"]]
    return np.stack(
        [
            tilt_rad(rows),
            np.linalg.norm(spin, axis=1),
            np.maximum(-velocity[:, 1], 0.0),
            np.abs(velocity[:, 2]),
        ],
        axis=1,
    )


def tilt_rad(rows: np.ndarray) -> np.ndarray:
    x, _, z, _ = rows[:, ROW["rotation_xyzw"]].T
    return np.arccos(np.clip(1.0 - 2.0 * (x * x + z * z), -1.0, 1.0))


@dataclass(frozen=True)
class Flown:
    """How each car's episode went."""

    # The eval report's row per car.
    episodes: list[dict[str, Any]]
    tracker: Tracker

    def landed(self) -> np.ndarray:
        return np.array([episode["success"] for episode in self.episodes], bool)


@dataclass(frozen=True)
class AirState:
    """A car at the moment its thrusters can first act, with no more pushes to come."""

    # Angular velocity about the body's roll, yaw and pitch axes.
    spin_body_rad_s: tuple[float, float, float]
    height_m: float
    vertical_speed_m_s: float
    air_kg: float
    time_left_s: float
    # How far ahead the finish is, where crossing it in the air counts (stage G).
    finish_ahead_m: float | None = None


def finish_ahead_m(scenario: dict[str, Any], position_m: np.ndarray) -> float:
    """How far `position_m` is short of the finish line of `scenario`, along its heading."""
    finish = next(p for p in scenario["course"]["pieces"] if p["type"] == "finish")
    yaw = math.radians(finish.get("yaw", 0.0))
    x_m = finish["pos"][0] - position_m[0]
    z_m = finish["pos"][2] - position_m[2]
    # Yaw turns about +Y, so a positive yaw swings +X towards -Z.
    return float(x_m * math.cos(yaw) - z_m * math.sin(yaw))


@dataclass(frozen=True)
class Probe:
    """Where the thrusters can first act on a start, and the car there."""

    release_step: int
    # None unless the car is in the air with no more pushes to come.
    state: AirState | None


class Flyer:
    """One stage and mode on MuJoCo, flying as many cars at once as it is asked to."""

    def __init__(
        self,
        stage: str,
        mode: str,
        policy_json: str,
        threads: int,
        inputs: SimInputs | None = None,
    ) -> None:
        """`inputs` is flown, with its car, instead of the repo's files."""
        self.stage, self.mode = stage, mode
        self.policy_json = policy_json
        self.threads = threads
        self.inputs = inputs
        # None flies the default car's model.
        self.urdf = None if inputs is None else inputs.urdf
        self.config_json = load_sim_config(mode, stage, inputs=inputs)
        config = json.loads(self.config_json)
        scenarios = tomllib.loads(config["scenarios_toml"])
        self.success_hold_s = float(scenarios["episode"]["success_hold_s"])
        # Stage G has no table of its own: each scenario sets its time limit.
        self._stage_limit_s = None
        if stage != SCENARIO_STAGE:
            table = "episode" if stage in "AB" else f"stage_{stage.lower()}"
            self._stage_limit_s = float(scenarios[table]["time_limit_s"])
        self._scenarios: dict[int, dict[str, Any]] = {}
        self.limits = SaveLimit(self.config_json)
        self._cars: dict[int, MujocoCars] = {}

    def scenario(self, seed: int) -> dict[str, Any]:
        """The stage G scenario of `seed`, as its saved file holds it."""
        if seed not in self._scenarios:
            rules = MujocoEval("off", self.config_json, 1, seed, None)
            self._scenarios[seed] = json.loads(rules.scenario_jsons()[0])
        return self._scenarios[seed]

    def time_limit_s(self, seed: int) -> float:
        if self._stage_limit_s is not None:
            return self._stage_limit_s
        return float(self.scenario(seed)["time_limit_s"])

    def control_steps(self, seed: int) -> int:
        """The control steps a throttle table of the start `seed` holds."""
        return math.ceil(self.time_limit_s(seed) * CONTROL_STEPS_PER_S)

    def rules_out(self, state: AirState) -> bool:
        """True if the physical limit says nothing can save a car in `state`."""
        return self.limits.rules_out(**asdict(state))

    def controller(self, name: str, first_seed: int, count: int) -> tuple[Flown, np.ndarray]:
        """The named controller on `count` seeds from `first_seed`, and what it commanded:
        cars × control steps × nozzles. An impossible stage G seed has no car."""
        rules = self._controller_rules(name, first_seed, count)
        seeds = rules.seeds()
        steps = max(self.control_steps(seed) for seed in seeds)
        commanded = np.zeros((len(seeds), steps, NOZZLES), np.float32)

        def record(tracker: Tracker, commands: np.ndarray, active: np.ndarray) -> None:
            if tracker.step % PHYSICS_STEPS_PER_CONTROL_STEP:
                return
            control_step = tracker.step // PHYSICS_STEPS_PER_CONTROL_STEP
            records, _ = rules.control_records(active)
            commanded[active, control_step] = records[active, :NOZZLES]

        return self._fly(rules, record), commanded

    def outcome(self, name: str, first_seed: int, count: int) -> Flown:
        """`controller` without keeping what it commanded."""
        return self._fly(self._controller_rules(name, first_seed, count))

    def _controller_rules(self, name: str, first_seed: int, count: int) -> MujocoEval:
        policy = None if name in ("pd", "off") else self.policy_json
        return MujocoEval(name, self.config_json, count, first_seed, policy)

    def plans(self, seed: int, tables: np.ndarray) -> Flown:
        """One car per table (cars × control steps × nozzles), all on the start `seed`."""
        seeds = np.full(len(tables), seed, np.uint64)
        rules = MujocoEval.from_plans(self.config_json, seeds, tables.astype(np.float32))
        return self._fly(rules)

    def lands_again(self, seed: int, table: np.ndarray) -> bool:
        """Whether `table` lands the start `seed` in a simulator of its own."""
        fresh = Flyer(self.stage, self.mode, self.policy_json, 1, self.inputs)
        return bool(fresh.plans(seed, table[None]).landed()[0])

    def probe(self, seed: int) -> Probe:
        """Flies the start with every valve shut and with every valve asked open: the
        thrusters are locked until the second car's first valve opens."""
        tables = np.zeros((2, self.control_steps(seed), NOZZLES), np.float32)
        tables[1] = 1.0
        rules = MujocoEval.from_plans(self.config_json, np.full(2, seed, np.uint64), tables)
        shut_rows: list[np.ndarray] = []
        opened: list[int] = []
        pushes: list[int] = []

        def watch(tracker: Tracker, commands: np.ndarray, active: np.ndarray) -> None:
            if active[0]:
                shut_rows.append(tracker.rows[0].copy())
                pushed = commands[0, COMMAND["push_n_s"]].any()
                if pushed or commands[0, COMMAND["angular_push_n_m_s"]].any():
                    pushes.append(tracker.step)
            if active[1] and not opened and tracker.rows[1, ROW["valve_openings"]].any():
                opened.append(tracker.step)

        self._fly(rules, watch)
        release = opened[0] if opened else 0
        return Probe(release, self._air_state(seed, shut_rows, release, pushes))

    def _expected_pushes(self, seed: int) -> int | None:
        """The pushes before the limit can speak of the start `seed`; None where it cannot."""
        if self.stage == SCENARIO_STAGE:
            holds = scenario_verdicts(self.config_json, [seed]) != ["unknown"]
            return 1 if holds else None
        return {"A": 0, "B": 0, "F": 1}.get(self.stage)

    def _air_state(
        self, seed: int, shut_rows: list[np.ndarray], release: int, pushes: list[int]
    ) -> AirState | None:
        """The car as the thrusters take over. Only for the drops (A), the tip-overs (B),
        the flight (F) once its one plate has pushed and the stage G scenarios the limit
        holds for; the other starts can be pushed again."""
        if len(pushes) != self._expected_pushes(seed) or any(push > release for push in pushes):
            return None
        # The shut car's state after the release step: a push on that step is in it.
        row = shut_rows[min(release, len(shut_rows) - 1)]
        rotation = row[ROW["rotation_xyzw"]]
        spin = rotate_to_body(rotation, row[ROW["angular_velocity_rad_s"]])
        spin_x, spin_y, spin_z = (float(w) for w in spin)
        ahead_m = None
        if self.stage == SCENARIO_STAGE:
            ahead_m = finish_ahead_m(self.scenario(seed), row[ROW["position_m"]])
        return AirState(
            spin_body_rad_s=(spin_x, spin_y, spin_z),
            height_m=float(row[ROW["position_m"]][1]),
            vertical_speed_m_s=float(row[ROW["linear_velocity_m_s"]][1]),
            air_kg=float(row[ROW["air_kg"]][0]),
            time_left_s=self.time_limit_s(seed) - release * physics_dt_s(),
            finish_ahead_m=ahead_m,
        )

    def _cars_for(self, count: int) -> MujocoCars:
        if count not in self._cars:
            threads = min(self.threads, count)
            self._cars[count] = MujocoCars(count, self.config_json, threads, self.urdf)
        return self._cars[count]

    def _fly(
        self,
        rules: MujocoEval,
        record: Callable[[Tracker, np.ndarray, np.ndarray], None] | None = None,
    ) -> Flown:
        cars = self._cars_for(len(rules.seeds()))
        cars.place(rules)
        tracker = Tracker(cars.rows)

        def watch(commands: np.ndarray, active: np.ndarray) -> None:
            if record is not None:
                record(tracker, commands, active)
            tracker(commands, active)

        cars.fly(rules, watch=watch)
        return Flown(json.loads(rules.report())["episodes"], tracker)

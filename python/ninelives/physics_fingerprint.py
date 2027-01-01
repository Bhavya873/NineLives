"""The physics fingerprint: a fixed set of MuJoCo flights with set throttles and no
controller, each hashed from its end state and events. It changes when the simulator's code
or settings change what a flight does, which `physics_hash` (four settings files) misses.

    python -m ninelives.physics_fingerprint --save before.json
    ... make the change and rebuild both modules ...
    python -m ninelives.physics_fingerprint --compare before.json

`--compare` also takes an eval report. It prints "same" (exit 0) or the flights that changed
(exit 1); what cannot be compared exits 2. It flies the car's files as they are now, so a
report made from a training setup's own texts can differ for that reason alone.

It does not cover observations, rewards, controllers, control delay or sensor noise.
"""

import argparse
import functools
import hashlib
import json
import logging
import math
import platform
import sys
import time
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np

from ninelives import fingerprint
from ninelives.env import performance_cores
from ninelives.fingerprint import PhysicsFingerprint
from ninelives.mujoco_batch import MujocoCars
from ninelives.sim_config import (
    AIR_MODELS,
    CARS,
    DEFAULT_AIR,
    DEFAULT_CAR,
    OutsideForces,
    SimInputs,
    load_sim_config,
)
from ninelives_sim import MujocoEval, mujoco_command_fields, mujoco_row_fields, nozzle_names

log = logging.getLogger(__name__)

# The state hashed at a flight's end. Listed, so that a new row field changes no hash;
# contacts are left out because their order is not physics.
STATE_FIELDS = (
    "position_m",
    "rotation_xyzw",
    "linear_velocity_m_s",
    "angular_velocity_rad_s",
    "wheel_contact",
    "suspension_m",
    "valve_openings",
    "air_kg",
    "air_used_kg",
    "tank_idle_s",
)
LIFT_NOZZLES = ("L_FL", "L_FR", "L_RL", "L_RR")
# Columns of a placement and of the winds (crates/nl-py/src/mujoco_episodes.rs).
PLACEMENT_AIR = 13
PLACEMENT_WHEEL_SPIN = 14
# A parked car's centre is about this high.
REST_HEIGHT_M = 0.6
# High enough that the thruster interlock is open and the ground is out of reach.
AIR_HEIGHT_M = 10.0
# The share of a tank that the low-tank flight starts with.
LOW_AIR_SHARE = 0.08
WIND_YAW_RAD = 0.7
WIND_SEED = 7
# The fixed change of the flight that covers the code for cars unlike the plain one.
CHANGED_CAR = {"mass_factor": 1.2}


def _course(piece: dict[str, Any]) -> str:
    """A flat course holding one piece."""
    return json.dumps(
        {
            "version": 1,
            "name": "Fingerprint",
            "start": {"pos": [0.0, 0.7, 0.0]},
            "bounds": {"min": [-50.0, -20.0, -50.0], "max": [200.0, 100.0, 50.0]},
            "pieces": [piece],
        }
    )


RAMP_COURSE = _course(
    {"type": "ramp", "pos": [5.0, 0.0, 0.0], "length": 8.0, "width": 10.0, "angle_deg": 12.0}
)
# A parked car turned across the lane: 1.9 m along X, which fits between the wheels, so a
# car dropped on it lands on its underbody.
SCRAPE_BLOCK_M = 0.6
SCRAPE_COURSE = _course(
    {
        "type": "car_row",
        "pos": [0.0, 0.0, 2.25],
        "yaw": 90.0,
        "count": 1,
        "height": SCRAPE_BLOCK_M,
    }
)


@dataclass(frozen=True)
class Flight:
    """One scripted flight: where the car starts, what it asks for and for how long."""

    name: str
    steps: int
    height_m: float = AIR_HEIGHT_M
    pitch_deg: float = 0.0
    roll_deg: float = 0.0
    velocity_m_s: tuple[float, float, float] = (0.0, 0.0, 0.0)
    spin_rad_s: tuple[float, float, float] = (0.0, 0.0, 0.0)
    throttles: dict[str, float] = field(default_factory=dict)
    hop_at_step: int | None = None
    boost: bool = False
    # The driver's pedal and steering, which only `cpp/` applies.
    pedal: float = 0.0
    steer: float = 0.0
    rolling: bool = False
    air_share: float | None = None
    wind: bool = False
    mode: str = "realistic"
    course: str | None = None
    changed_car: bool = False


def _lift(throttle: float) -> dict[str, float]:
    return dict.fromkeys(LIFT_NOZZLES, throttle)


def _nozzle_flight(name: str) -> str:
    return f"nozzle_{name}"


FLIGHTS = (
    Flight(
        "free_fall",
        120,
        height_m=30.0,
        velocity_m_s=(20.0, 0.0, 6.0),
        spin_rad_s=(1.0, 0.5, 0.8),
    ),
    Flight("flip", 90, spin_rad_s=(6.0, 0.0, 0.0), throttles={"L_FR": 1.0, "L_RR": 1.0}),
    *(Flight(_nozzle_flight(name), 48, throttles={name: 1.0}) for name in nozzle_names()),
    Flight("tank_low", 72, throttles=_lift(1.0), air_share=LOW_AIR_SHARE),
    Flight(
        "ramp_take_off",
        96,
        height_m=REST_HEIGHT_M,
        velocity_m_s=(20.0, 0.0, 0.0),
        pedal=1.0,
        steer=0.2,
        rolling=True,
        course=RAMP_COURSE,
    ),
    # Ends while the springs still move: a car at rest would hide a change to them.
    Flight("wheel_landing", 78, height_m=1.5, pitch_deg=-3.0, roll_deg=4.0),
    # Meets the ground just over crash_impact_speed_m_s, so a change to that rule shows.
    Flight(
        "hard_hit",
        12,
        height_m=1.9,
        pitch_deg=-50.0,
        roll_deg=5.0,
        velocity_m_s=(0.0, -5.85, 0.0),
    ),
    Flight(
        "scrape",
        60,
        height_m=SCRAPE_BLOCK_M + 0.47,
        velocity_m_s=(0.0, -1.0, 0.0),
        course=SCRAPE_COURSE,
    ),
    Flight("hop", 72, height_m=REST_HEIGHT_M, hop_at_step=12),
    Flight("boost", 60, height_m=REST_HEIGHT_M, boost=True),
    Flight("wind", 120, height_m=30.0, wind=True),
    Flight("arcade", 72, throttles={**_lift(0.5), "S_FL": 1.0}, mode="arcade"),
    Flight("changed_car", 72, throttles={**_lift(0.5), "B_L": 1.0}, changed_car=True),
)


def flight_plan(config: dict[str, Any]) -> tuple[list[Flight], dict[str, str]]:
    """The flights these settings allow, each in its mode, and the parts left out."""
    vehicle = tomllib.loads(config["vehicle_toml"])
    modes = tomllib.loads(config["modes_toml"])
    # The air model's table is not a mode.
    modes.pop("pressure_air", None)
    storm = tomllib.loads(config["scenarios_toml"])["wind"]["storm"]
    forces = {n["name"]: n["max_force_n"] for n in vehicle["thrusters"]["nozzles"]}
    limited = [name for name, mode in modes.items() if not mode["unlimited_air"]]
    unlimited = [name for name, mode in modes.items() if mode["unlimited_air"]]
    impossible = {
        _nozzle_flight(name): "the nozzle has no force"
        for name, force in forces.items()
        if force == 0
    }
    if modes["realistic"]["hop_ff"] == 0:
        impossible["hop"] = "hop_ff is 0"
    if modes["realistic"]["boost_ff"] == 0:
        impossible["boost"] = "boost_ff is 0"
    if storm["mean_speed_m_s"] == 0 and storm["gust_std_m_s"] == 0:
        impossible["wind"] = "the storm wind is calm"
    if not limited:
        impossible["tank_low"] = "no mode has a limited tank"
    if not unlimited:
        impossible["unlimited_air"] = "no mode has unlimited air"
    flights = [
        replace(flight, mode=limited[0]) if flight.name == "tank_low" else flight
        for flight in FLIGHTS
        if flight.name not in impossible
    ]
    return flights, impossible


def _rotation_xyzw(pitch_deg: float, roll_deg: float) -> tuple[float, float, float, float]:
    """Roll about +X, then pitch (nose up) about +Z."""
    half_pitch, half_roll = math.radians(pitch_deg) / 2, math.radians(roll_deg) / 2
    cp, sp = math.cos(half_pitch), math.sin(half_pitch)
    cr, sr = math.cos(half_roll), math.sin(half_roll)
    return (cp * sr, sp * sr, sp * cr, cp * cr)


def _slices(layout: list[tuple[str, int]]) -> dict[str, slice]:
    ends = np.cumsum([width for _, width in layout])
    return {name: slice(end - width, end) for (name, width), end in zip(layout, ends, strict=True)}


def _event_text(event: str) -> str:
    return json.dumps(json.loads(event), sort_keys=True)


def _place(
    cars: MujocoCars, rules: MujocoEval, flights: list[Flight], config: dict[str, Any]
) -> None:
    """Puts each car at its flight's start, with its air, wheel spin and wind."""
    placements = list(rules.placements())
    poses, winds, seeds = placements[1], placements[5], placements[6]
    radius_m = tomllib.loads(config["vehicle_toml"])["wheels"]["radius_m"]
    modes = tomllib.loads(config["modes_toml"])
    storm = tomllib.loads(config["scenarios_toml"])["wind"]["storm"]
    for car, flight in enumerate(flights):
        if flight.air_share is not None:
            capacity_kg = modes[flight.mode]["tank_capacity_kg"]
            poses[car, PLACEMENT_AIR] = flight.air_share * capacity_kg
        if flight.rolling:
            poses[car, PLACEMENT_WHEEL_SPIN] = flight.velocity_m_s[0] / radius_m
        if flight.wind:
            winds[car] = (
                storm["mean_speed_m_s"],
                storm["gust_std_m_s"],
                storm["gust_time_constant_s"],
                WIND_YAW_RAD,
            )
            seeds[car] = WIND_SEED
    cars.batch.place(*placements)


def _set_controls(rules: MujocoEval, flights: list[Flight], step: int) -> None:
    throttles = np.array(
        [[flight.throttles.get(name, 0.0) for name in nozzle_names()] for flight in flights],
        np.float32,
    )
    buttons = [
        (flight.hop_at_step is not None and step >= flight.hop_at_step, flight.boost)
        for flight in flights
    ]
    rules.set_controls(throttles, buttons)


def fly_batch(
    config: dict[str, Any], urdf: str, flights: list[Flight], threads: int
) -> Iterator[tuple[Flight, np.ndarray, list[tuple[int, str]]]]:
    """Flies flights that share a mode, course and car; yields each with its last state row
    and its events as (step, JSON)."""
    first = flights[0]
    settings = {**config, "mode": first.mode}
    if first.changed_car:
        settings["change"] = CHANGED_CAR
    config_json = json.dumps(settings)
    starts = np.array(
        [
            (
                0.0,
                flight.height_m,
                0.0,
                *_rotation_xyzw(flight.pitch_deg, flight.roll_deg),
                *flight.velocity_m_s,
                *flight.spin_rad_s,
            )
            for flight in flights
        ],
        np.float32,
    )
    rules = MujocoEval("off", config_json, len(flights), 0, course_json=first.course, starts=starts)
    cars = MujocoCars(len(flights), config_json, threads, urdf)
    _place(cars, rules, flights, settings)
    command = _slices(mujoco_command_fields())
    pedals = np.array([flight.pedal for flight in flights], np.float32)
    steers = np.array([flight.steer for flight in flights], np.float32)
    rows = np.zeros_like(cars.rows)
    events: list[list[tuple[int, str]]] = [[] for _ in flights]
    for step in range(max(flight.steps for flight in flights)):
        if not rules.stepping():
            break
        _set_controls(rules, flights, step)
        commands, active = rules.begin_physics_step()
        commands[:, command["pedal"].start] = pedals
        commands[:, command["steer"].start] = steers
        cars.batch.step(commands, active, cars.rows)
        rules.finish_physics_step(cars.rows)
        flying = active & np.array([step < flight.steps for flight in flights])
        rows[flying] = cars.rows[flying]
        for car, event in rules.control_records(active)[1]:
            if flying[car]:
                events[car].append((step, _event_text(event)))
    yield from zip(flights, rows, events, strict=True)


def flight_hash(row: np.ndarray, events: list[tuple[int, str]]) -> str:
    """SHA-256 of a flight's end state and events."""
    fields = _slices(mujoco_row_fields())
    digest = hashlib.sha256()
    for name in STATE_FIELDS:
        digest.update(name.encode() + row[fields[name]].tobytes())
    digest.update(json.dumps(events).encode())
    return digest.hexdigest()


def physics_fingerprint(config_json: str, urdf: str, threads: int) -> PhysicsFingerprint:
    """Flies every flight with this config's car, air and world settings. The stage, mode,
    randomization and controller of `config_json` are not used."""
    import mujoco

    config = json.loads(config_json)
    for name in ("change", "residual", "controller"):
        config.pop(name, None)
    config.update(stage="A", randomize=False, randomize_mode=True, randomize_share=1.0)
    # The flights set their own wind, and no shove may move them.
    forces = OutsideForces.of(config["scenarios_toml"])
    if forces.strength > 0:
        config["scenarios_toml"] = replace(forces, strength=0.0).write(config["scenarios_toml"])
    flights, skipped = flight_plan(config)
    batches: dict[tuple[str, str | None, bool], list[Flight]] = {}
    for flight in flights:
        batches.setdefault((flight.mode, flight.course, flight.changed_car), []).append(flight)
    hashes = {
        flight.name: flight_hash(row, events)
        for batch in batches.values()
        for flight, row, events in fly_batch(config, urdf, batch, threads)
    }
    return PhysicsFingerprint(
        f"{platform.system()}-{platform.machine()}",
        mujoco.__version__,
        tuple(sorted(hashes.items())),
        tuple(sorted(skipped.items())),
    )


@functools.lru_cache(maxsize=8)
def cached_physics_fingerprint(config_json: str, urdf: str) -> PhysicsFingerprint:
    """`physics_fingerprint` once per process and settings: training runs an eval at every
    checkpoint."""
    return physics_fingerprint(config_json, urdf, performance_cores())


def car_fingerprint(car: str, air: str = DEFAULT_AIR) -> PhysicsFingerprint:
    """The fingerprint of `car`'s files as they are now, with the `air` model."""
    inputs = SimInputs.read(car, air)
    return physics_fingerprint(load_sim_config(inputs=inputs), inputs.urdf, performance_cores())


def read_saved(path: Path, car: str, air: str = DEFAULT_AIR) -> PhysicsFingerprint:
    """The fingerprint in a saved file or report of `car` and `air`; ValueError if it has
    none."""
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("it is not a JSON object")
        saved = fingerprint.from_report(data)
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read {path}: {error}") from error
    if saved is None:
        raise ValueError(f"{path} has {fingerprint.NO_FINGERPRINT}")
    # A report names its car and air only when they are not the defaults.
    saved_car = data.get("car", DEFAULT_CAR)
    if saved_car != car:
        raise ValueError(f"{path} is of the car {saved_car!r}, not {car!r}: pass --car")
    saved_air = data.get("air", DEFAULT_AIR)
    if saved_air != air:
        raise ValueError(f"{path} is of the air model {saved_air!r}, not {air!r}: pass --air")
    return saved


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Show whether the physics moved.")
    parser.add_argument("--car", choices=tuple(CARS), default=DEFAULT_CAR, help="which car")
    parser.add_argument("--air", choices=AIR_MODELS, default=DEFAULT_AIR, help="the air model")
    parser.add_argument("--save", type=Path, help="write the fingerprint to this file")
    parser.add_argument(
        "--compare", type=Path, help="compare with a saved fingerprint or an eval report"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        # Read before flying, so that a bad file fails at once, and before --save, which
        # may name the same one.
        saved = None if args.compare is None else read_saved(args.compare, args.car, args.air)
        start_s = time.perf_counter()
        current = car_fingerprint(args.car, args.air)
        seconds = time.perf_counter() - start_s
        if args.save is not None:
            stored = {
                fingerprint.KEY: current.to_dict(),
                "car": args.car,
                "air": args.air,
                "seconds": round(seconds, 3),
            }
            args.save.write_text(json.dumps(stored, indent=2) + "\n")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if saved is None:
        print(json.dumps(current.to_dict(), indent=2))
        return
    reason = fingerprint.incomparable(saved, current)
    if reason is not None:
        parser.error(f"cannot compare with {args.compare}: {reason}")
    changed = fingerprint.changed_flights(saved, current)
    if changed:
        print(f"changed: {', '.join(changed)}")
        sys.exit(1)
    print("same")


if __name__ == "__main__":
    main()

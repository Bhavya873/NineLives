"""The physical limit that rules a start out, whatever the thrusters do.

A car in the air sheds angular momentum no faster than the torque on it. The thrusters
also give no more than the air in their tank can push; air drag uses no air. A start is
impossible only if

    |I·w0| − I_max·w_land  >  min(t_thr · T, r_max · v_e · m_air) + t_drag · T

so it still spins faster than any landing allows when it reaches the ground. Every term is
taken on the generous side (docs/EXPERIMENTS.md, "Which bad starts can be saved").
"""

import itertools
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

GRAVITY_M_S2 = 9.81


@dataclass(frozen=True)
class CarLimits:
    """What bounds how fast one car, in one mode, can stop spinning."""

    mass_kg: float
    inertia_kg_m2: tuple[float, float, float]
    # The largest torque of any open and shut nozzles.
    max_thruster_torque_n_m: float
    # The most torque air drag can add; it lasts however much air is left.
    max_drag_torque_n_m: float
    # The longest lever of any one nozzle about the centre of mass.
    max_lever_m: float
    exhaust_speed_m_s: float
    unlimited_air: bool
    # The fastest spin a car can touch down with and not crash.
    landing_spin_rad_s: float
    # Where the centre of mass is when the car lies flat on the ground.
    touch_height_m: float
    drag_per_m: float


def car_limits(vehicle: dict[str, Any], mode: dict[str, Any]) -> CarLimits:
    """The limits of the car in `vehicle` (vehicle.toml) under `mode` (a modes.toml table)."""
    thrusters = vehicle["thrusters"]
    positions = np.array([n["position_m"] for n in thrusters["nozzles"]], float)
    directions = np.array([n["direction"] for n in thrusters["nozzles"]], float)
    forces = np.array([n["max_force_n"] for n in thrusters["nozzles"]], float)
    levers = np.cross(positions, directions)
    torques = levers * (forces * mode["thrust_scale"])[:, None]
    choices = np.array(list(itertools.product((0.0, 1.0), repeat=len(forces))))
    thruster_torque = np.linalg.norm(choices @ torques, axis=1).max()

    drag = vehicle["air_drag"]
    mass_kg = vehicle["chassis"]["dry_mass_kg"]
    drag_n_per_m2_s2 = 0.5 * drag["air_density_kg_m3"] * max(drag["drag_area_m2"])
    top_speed_m_s = vehicle["drive"]["boost_max_speed_m_s"]
    drag_lever_m = math.hypot(*drag["center_of_pressure_offset_m"])

    half_height_m = vehicle["chassis"]["half_extents_m"][1]
    return CarLimits(
        mass_kg=mass_kg,
        inertia_kg_m2=tuple(vehicle["chassis"]["inertia_kg_m2"]),
        max_thruster_torque_n_m=float(thruster_torque),
        max_drag_torque_n_m=drag_lever_m * drag_n_per_m2_s2 * top_speed_m_s**2,
        max_lever_m=float(np.linalg.norm(levers, axis=1).max()),
        exhaust_speed_m_s=thrusters["exhaust_speed_m_s"],
        unlimited_air=mode["unlimited_air"],
        landing_spin_rad_s=vehicle["events"]["crash_impact_speed_m_s"] / half_height_m,
        touch_height_m=half_height_m,
        drag_per_m=drag_n_per_m2_s2 / mass_kg,
    )


@dataclass(frozen=True)
class AirState:
    """A car at the moment its thrusters can first act, with no more pushes to come."""

    # Angular velocity about the body's roll, yaw and pitch axes.
    spin_body_rad_s: tuple[float, float, float]
    height_m: float
    vertical_speed_m_s: float
    air_kg: float
    time_left_s: float


def time_to_ground_s(car: CarLimits, state: AirState) -> float:
    """The longest the car can stay off the ground: all its air pushes it up at once, it
    rises without drag and falls against the largest drag. Never more than the time left."""
    if car.unlimited_air:
        return state.time_left_s
    speed = state.vertical_speed_m_s + car.exhaust_speed_m_s * state.air_kg / car.mass_kg
    rise_s = max(speed, 0.0) / GRAVITY_M_S2
    apex_m = state.height_m + max(speed, 0.0) ** 2 / (2 * GRAVITY_M_S2)
    drop_m = max(apex_m - car.touch_height_m, 0.0)
    # Fall from rest with quadratic drag: h = ln(cosh(t·sqrt(g·k))) / k, solved for t.
    exponent = car.drag_per_m * drop_m
    # acosh(e^x) = x + ln(1 + sqrt(1 - e^(-2x))), which does not overflow for a high apex.
    fall_s = (exponent + math.log1p(math.sqrt(-math.expm1(-2 * exponent)))) / math.sqrt(
        GRAVITY_M_S2 * car.drag_per_m
    )
    return min(rise_s + fall_s, state.time_left_s)


def is_impossible(car: CarLimits, state: AirState) -> bool:
    """True if no thruster commands can slow the spin enough before the ground."""
    momentum = math.hypot(
        *(i * w for i, w in zip(car.inertia_kg_m2, state.spin_body_rad_s, strict=True))
    )
    excess = momentum - max(car.inertia_kg_m2) * car.landing_spin_rad_s
    aloft_s = time_to_ground_s(car, state)
    of_the_thrusters = car.max_thruster_torque_n_m * aloft_s
    if not car.unlimited_air:
        of_the_air = car.max_lever_m * car.exhaust_speed_m_s * state.air_kg
        of_the_thrusters = min(of_the_thrusters, of_the_air)
    return excess > of_the_thrusters + car.max_drag_torque_n_m * aloft_s

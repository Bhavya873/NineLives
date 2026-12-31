"""The left-right mirror of everything a flight is made of: the car's state, its
observation, nozzles, wheels, wind and drawn car. A car and its mirror image, flown with
mirrored commands, should move as mirror images.

The mirror flips Z (+X forward, +Y up, +Z right). A vector (position, velocity, force)
changes the sign of z; a spin changes the signs of x and y, and so does a rotation's
quaternion (x, y, z, w). Every function takes rows of one kind and returns new rows;
applying it twice gives the rows back.
"""

import numpy as np

from ninelives_sim import mujoco_car_fields, nozzle_names, obs_spec

# Position 3, rotation (x, y, z, w) 4, linear velocity 3, angular velocity 3: a start, or
# the first numbers of a physics row.
STATE_LENGTH = 13
STATE_SIGNS = np.array([1, 1, -1, -1, -1, 1, 1, 1, 1, -1, -1, -1, 1], np.float32)
# Observation values that point right, or turn about an axis in the mirror's plane.
NEGATED_OBSERVATIONS = (
    "gravity_dir_body.z",
    "ang_vel_body.x",
    "ang_vel_body.y",
    "lin_vel_body.z",
    "driver_steer",
    "heading_error.sin",
)
# FL, FR, RL, RR.
WHEEL_ORDER = np.array([1, 0, 3, 2])
# Mean speed, gust size, gust time constant, direction (yaw).
WIND_LENGTH = 4


def other_side(name: str) -> str:
    """The name of the part on the other side: nozzle and wheel names end in L or R for
    the side ("L_FL", "B_R"), or in front or rear and then the side ("wheel_contact.rl")."""
    swapped = {"l": "r", "r": "l", "L": "R", "R": "L"}
    return name[:-1] + swapped[name[-1]]


def nozzle_order() -> np.ndarray:
    """For each nozzle, the index of the one across from it."""
    names = nozzle_names()
    return np.array([names.index(other_side(name)) for name in names])


def observation_map() -> tuple[np.ndarray, np.ndarray]:
    """For each observation value, the index its mirror comes from and the sign."""
    names = [field["name"] for field in obs_spec()]
    paired = ("wheel_contact.", "suspension_compression.", "prev_action.")
    order = [
        names.index(other_side(name)) if name.startswith(paired) else index
        for index, name in enumerate(names)
    ]
    signs = [-1 if name in NEGATED_OBSERVATIONS else 1 for name in names]
    return np.array(order), np.array(signs, np.float32)


def require_width(rows: np.ndarray, width: int, what: str) -> None:
    if rows.ndim != 2 or rows.shape[1] != width:
        raise ValueError(f"{what} must have shape (cars, {width}), not {rows.shape}")


def mirror_states(states: np.ndarray) -> np.ndarray:
    """Starts or physics states (cars × `STATE_LENGTH`), mirrored."""
    require_width(states, STATE_LENGTH, "states")
    return states * STATE_SIGNS


def mirror_observations(observations: np.ndarray) -> np.ndarray:
    order, signs = observation_map()
    require_width(observations, len(order), "observations")
    return observations[:, order] * signs


def mirror_nozzles(throttles: np.ndarray) -> np.ndarray:
    """Anything with one value per nozzle: throttles or largest forces."""
    order = nozzle_order()
    require_width(throttles, len(order), "nozzle values")
    return throttles[:, order]


def mirror_wheels(wheels: np.ndarray) -> np.ndarray:
    """Anything with one value per wheel: contacts or suspension lengths."""
    require_width(wheels, len(WHEEL_ORDER), "wheel values")
    return wheels[:, WHEEL_ORDER]


def mirror_winds(winds: np.ndarray) -> np.ndarray:
    """Steady winds (cars × `WIND_LENGTH`). Gusts come from a seed and have no mirror
    image, so a wind with gusts is refused."""
    require_width(winds, WIND_LENGTH, "winds")
    if winds[:, 1].any():
        raise ValueError("a gusting wind cannot be mirrored: its gust size must be 0")
    return winds * np.array([1, 1, 1, -1], winds.dtype)


def mirror_cars(cars: np.ndarray) -> np.ndarray:
    """Drawn cars (cars × the `mujoco_car_fields` row): the centre of mass moves to the
    other side and the nozzles swap forces. The inertia is about the body's own axes, and
    a mirror leaves those three numbers as they are."""
    fields = mujoco_car_fields()
    ends = np.cumsum([width for _, width in fields])
    start = {name: end - width for (name, width), end in zip(fields, ends, strict=True)}
    require_width(cars, int(ends[-1]), "cars")
    mirrored = cars.copy()
    mirrored[:, start["center_of_mass_m"] + 2] *= -1
    forces = slice(start["max_force_n"], start["max_force_n"] + len(nozzle_names()))
    mirrored[:, forces] = mirror_nozzles(cars[:, forces])
    return mirrored

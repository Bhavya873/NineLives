"""Reads and checks what the car's URDF is built from: configs/vehicle.toml and
configs/car_model.toml. Values stay in the repo frame (+X forward, +Y up, +Z right)."""

import math
import tomllib
from dataclasses import dataclass
from pathlib import Path

Vector = tuple[float, float, float]

WHEEL_NAMES = ("fl", "fr", "rl", "rr")
# Signs of each wheel mount's x (forward) and z (right), in WHEEL_NAMES order.
WHEEL_CORNERS = ((1, -1), (1, 1), (-1, -1), (-1, 1))
NOZZLE_COUNT = 10


@dataclass(frozen=True)
class Nozzle:
    name: str
    position_m: Vector
    direction: Vector


@dataclass(frozen=True)
class Vehicle:
    mass_kg: float
    inertia_kg_m2: Vector  # roll (X), yaw (Y), pitch (Z)
    half_extents_m: Vector
    roof_half_extents_m: Vector
    chamfer_length_m: float
    chamfer_rise_m: float
    mount_points_m: tuple[Vector, ...]  # in WHEEL_NAMES order
    wheel_radius_m: float
    suspension_rest_length_m: float
    suspension_max_travel_m: float
    max_suspension_force_n: float
    friction_slip: float
    boost_max_speed_m_s: float
    max_steering_angle_rad: float
    max_steering_rate_rad_s: float
    nozzles: tuple[Nozzle, ...]


@dataclass(frozen=True)
class CarModel:
    wheel_mass_kg: float
    wheel_width_m: float
    rim_radius_m: float
    hub_mass_kg: float
    hub_radius_m: float
    hub_width_m: float


class Table:
    """One TOML table that names the file and field in every error."""

    def __init__(self, path: Path, values: dict, prefix: str = "") -> None:
        self.path = path
        self.values = values
        self.prefix = prefix

    def error(self, key: str, problem: str) -> ValueError:
        return ValueError(f"{self.path}: {self.prefix}{key} {problem}")

    def get(self, key: str) -> object:
        if key not in self.values:
            raise self.error(key, "is missing")
        return self.values[key]

    def table(self, key: str) -> "Table":
        value = self.get(key)
        if not isinstance(value, dict):
            raise self.error(key, "must be a table")
        return Table(self.path, value, f"{self.prefix}{key}.")

    def tables(self, key: str, count: int) -> list["Table"]:
        value = self.get(key)
        if not isinstance(value, list) or len(value) != count:
            raise self.error(key, f"must list {count} entries")
        items = {f"{key}[{i}]": item for i, item in enumerate(value)}
        indexed = Table(self.path, items, self.prefix)
        return [indexed.table(item_key) for item_key in items]

    def number(self, key: str) -> float:
        value = self.get(key)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise self.error(key, f"must be a number, got {value!r}")
        if not math.isfinite(value):
            raise self.error(key, f"must be finite, got {value}")
        return float(value)

    def positive(self, key: str) -> float:
        value = self.number(key)
        if value <= 0:
            raise self.error(key, f"must be positive, got {value}")
        return value

    def numbers(self, key: str, count: int) -> tuple[float, ...]:
        value = self.get(key)
        if not isinstance(value, list) or len(value) != count:
            raise self.error(key, f"must list {count} numbers")
        items = Table(self.path, {f"{key}[{i}]": v for i, v in enumerate(value)}, self.prefix)
        return tuple(items.number(f"{key}[{i}]") for i in range(count))

    def positives(self, key: str, count: int) -> tuple[float, ...]:
        values = self.numbers(key, count)
        if min(values) <= 0:
            raise self.error(key, f"must all be positive, got {list(values)}")
        return values


def read_toml(path: Path) -> Table:
    try:
        with path.open("rb") as file:
            return Table(path, tomllib.load(file))
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{path}: not valid TOML: {error}") from error


def load_vehicle(path: Path) -> Vehicle:
    root = read_toml(path)
    chassis = root.table("chassis")
    wheels = root.table("wheels")
    drive = root.table("drive")
    steering = root.table("steering")
    if "center_of_mass_offset_m" in chassis.values:
        if any(chassis.numbers("center_of_mass_offset_m", 3)):
            raise chassis.error(
                "center_of_mass_offset_m",
                "must be zero: the URDF's origin is the centre of mass",
            )
    chamfer_length_m, chamfer_rise_m = chassis.numbers("underside_chamfer_m", 2)
    half_extents_m = chassis.positives("half_extents_m", 3)
    if not 0 <= chamfer_length_m < half_extents_m[0]:
        raise chassis.error("underside_chamfer_m", "length must be shorter than half the body")
    if not 0 <= chamfer_rise_m < 2 * half_extents_m[1]:
        raise chassis.error("underside_chamfer_m", "rise must be lower than the body")
    return Vehicle(
        mass_kg=chassis.positive("dry_mass_kg"),
        inertia_kg_m2=chassis.positives("inertia_kg_m2", 3),
        half_extents_m=half_extents_m,
        roof_half_extents_m=chassis.positives("roof_half_extents_m", 3),
        chamfer_length_m=chamfer_length_m,
        chamfer_rise_m=chamfer_rise_m,
        mount_points_m=load_mount_points(wheels),
        wheel_radius_m=wheels.positive("radius_m"),
        suspension_rest_length_m=wheels.positive("suspension_rest_length_m"),
        suspension_max_travel_m=wheels.positive("suspension_max_travel_m"),
        max_suspension_force_n=wheels.positive("max_suspension_force_n"),
        friction_slip=wheels.positive("friction_slip"),
        boost_max_speed_m_s=drive.positive("boost_max_speed_m_s"),
        max_steering_angle_rad=steering.positive("max_angle_low_speed_rad"),
        max_steering_rate_rad_s=steering.positive("max_rate_rad_s"),
        nozzles=load_nozzles(root.table("thrusters")),
    )


def load_mount_points(wheels: Table) -> tuple[Vector, ...]:
    value = wheels.get("mount_points_m")
    if not isinstance(value, list) or len(value) != len(WHEEL_NAMES):
        raise wheels.error("mount_points_m", "must list 4 points (FL, FR, RL, RR)")
    points = []
    for index, (name, (front, right)) in enumerate(zip(WHEEL_NAMES, WHEEL_CORNERS, strict=True)):
        key = f"mount_points_m[{index}]"
        point = Table(wheels.path, {key: value[index]}, wheels.prefix).numbers(key, 3)
        if point[0] * front <= 0 or point[2] * right <= 0:
            raise wheels.error(key, f"is not on the {name.upper()} corner: order is FL, FR, RL, RR")
        points.append(point)
    return tuple(points)


def load_nozzles(thrusters: Table) -> tuple[Nozzle, ...]:
    nozzles: list[Nozzle] = []
    for index, entry in enumerate(thrusters.tables("nozzles", NOZZLE_COUNT)):
        name = entry.get("name")
        if not isinstance(name, str) or not name or name in {n.name for n in nozzles}:
            raise entry.error("name", f"of nozzle {index} must be a unique name, got {name!r}")
        direction = entry.numbers("direction", 3)
        if not math.isclose(math.hypot(*direction), 1.0, abs_tol=1e-6):
            raise entry.error("direction", f"of nozzle {name} must have length 1")
        nozzles.append(Nozzle(name, entry.numbers("position_m", 3), direction))
    return tuple(nozzles)


def load_car_model(path: Path) -> CarModel:
    root = read_toml(path)
    wheel = root.table("wheel")
    hub = root.table("hub")
    return CarModel(
        wheel_mass_kg=wheel.positive("mass_kg"),
        wheel_width_m=wheel.positive("width_m"),
        rim_radius_m=wheel.positive("rim_radius_m"),
        hub_mass_kg=hub.positive("mass_kg"),
        hub_radius_m=hub.positive("radius_m"),
        hub_width_m=hub.positive("width_m"),
    )

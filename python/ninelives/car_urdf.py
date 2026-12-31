"""Writes a car's URDF from its vehicle config and configs/car_model.toml.

    python -m ninelives.car_urdf                  # assets/car/car.urdf from vehicle.toml
    python -m ninelives.car_urdf --car reported   # the second car (docs/reported-car.md)

The repo frame is +X forward, +Y up, +Z right; URDF is +X forward, +Y left, +Z up.
Every joint is at zero with the suspension at rest length, and the whole car's mass,
centre of mass and inertia then equal vehicle.toml.
"""

import argparse
import math
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ninelives.car_config import (
    WHEEL_NAMES,
    CarModel,
    Nozzle,
    Vector,
    Vehicle,
    load_car_model,
    load_vehicle,
)
from ninelives.car_shape import COLOURS, Box, body_boxes
from ninelives.sim_config import CARS, CONFIGS_DIR, DEFAULT_CAR, car_files

VEHICLE_PATH = CARS[DEFAULT_CAR].vehicle
CAR_MODEL_PATH = CONFIGS_DIR / "car_model.toml"
URDF_PATH = CARS[DEFAULT_CAR].urdf

FRONT_WHEELS = WHEEL_NAMES[:2]
# Turns a cylinder's axis (URDF +Z) onto the axle (URDF Y).
AXLE_RPY = (math.pi / 2, 0.0, 0.0)
NO_OFFSET = (0.0, 0.0, 0.0)


def repo_to_urdf(vector: Sequence[float]) -> Vector:
    """A point or direction in the repo frame, in the URDF frame."""
    x, y, z = vector
    # Adding 0.0 turns -0.0 into 0.0, which atan2 would otherwise read as -180°.
    return (x + 0.0, -z + 0.0, y + 0.0)


@dataclass(frozen=True)
class MassPart:
    """A link's mass, where its centre is (chassis frame, URDF axes, all joints at zero)
    and its inertia tensor about that centre."""

    mass_kg: float
    centre_m: Vector
    inertia_kg_m2: np.ndarray


def cylinder_inertia(mass_kg: float, radius_m: float, width_m: float) -> np.ndarray:
    """A solid cylinder lying along the axle (URDF Y)."""
    across = mass_kg * (3 * radius_m**2 + width_m**2) / 12
    return np.diag([across, mass_kg * radius_m**2 / 2, across])


def point_inertia(mass_kg: float, position_m: Sequence[float]) -> np.ndarray:
    """What a point mass adds to the inertia about the origin (parallel-axis rule)."""
    p = np.asarray(position_m)
    return mass_kg * (p @ p * np.eye(3) - np.outer(p, p))


def chassis_mass_part(vehicle: Vehicle, others: Sequence[MassPart]) -> MassPart:
    """What the chassis must weigh, so that it plus `others` equals the config."""
    mass_kg = vehicle.mass_kg - sum(part.mass_kg for part in others)
    if mass_kg <= 0:
        raise ValueError("car_model.toml: wheels and hubs outweigh vehicle.toml's dry_mass_kg")
    moment = sum(part.mass_kg * np.asarray(part.centre_m) for part in others)
    centre_m = -moment / mass_kg
    roll, yaw, pitch = vehicle.inertia_kg_m2
    inertia = np.diag([roll, pitch, yaw]) - point_inertia(mass_kg, centre_m)
    for part in others:
        inertia -= part.inertia_kg_m2 + point_inertia(part.mass_kg, part.centre_m)
    low, middle, high = np.linalg.eigvalsh(inertia)
    if low <= 0 or high > low + middle:
        raise ValueError(
            "car_model.toml: wheels and hubs leave the chassis an impossible inertia "
            f"(principal moments {low:.6g}, {middle:.6g}, {high:.6g} kg·m²)"
        )
    return MassPart(mass_kg, tuple(centre_m.tolist()), inertia)


def text(value: float) -> str:
    # Rounding leftovers differ between platforms; write them as plain zero.
    return "0" if abs(value) < 1e-9 else f"{value:.9g}"


def triple(values: Sequence[float]) -> str:
    return " ".join(text(value) for value in values)


def add_origin(parent: ET.Element, xyz: Sequence[float], rpy: Sequence[float] = NO_OFFSET) -> None:
    ET.SubElement(parent, "origin", xyz=triple(xyz), rpy=triple(rpy))


def add_link(
    robot: ET.Element,
    name: str,
    part: MassPart | None = None,
    centre_of_mass_m: Sequence[float] = NO_OFFSET,
) -> ET.Element:
    """Adds a link, with `part`'s mass and inertia centred at `centre_of_mass_m` in the
    link's own frame."""
    link = ET.SubElement(robot, "link", name=name)
    if part is None:
        return link
    inertial = ET.SubElement(link, "inertial")
    add_origin(inertial, centre_of_mass_m)
    ET.SubElement(inertial, "mass", value=text(part.mass_kg))
    tensor = part.inertia_kg_m2
    ET.SubElement(
        inertial,
        "inertia",
        ixx=text(tensor[0, 0]),
        ixy=text(tensor[0, 1]),
        ixz=text(tensor[0, 2]),
        iyy=text(tensor[1, 1]),
        iyz=text(tensor[1, 2]),
        izz=text(tensor[2, 2]),
    )
    return link


def add_joint(
    robot: ET.Element,
    name: str,
    kind: str,
    links: tuple[str, str],
    xyz: Sequence[float],
    rpy: Sequence[float] = NO_OFFSET,
) -> ET.Element:
    joint = ET.SubElement(robot, "joint", name=name, type=kind)
    ET.SubElement(joint, "parent", link=links[0])
    ET.SubElement(joint, "child", link=links[1])
    add_origin(joint, xyz, rpy)
    return joint


def add_motion(
    joint: ET.Element, axis: Vector, limits: tuple[float, float, float, float] | None = None
) -> None:
    """Gives a moving joint its axis and, unless it spins freely, its
    (lower, upper, effort, velocity) limits."""
    ET.SubElement(joint, "axis", xyz=triple(axis))
    if limits is None:
        return
    lower, upper, effort, velocity = (text(value) for value in limits)
    ET.SubElement(joint, "limit", lower=lower, upper=upper, effort=effort, velocity=velocity)


def add_shape(
    link: ET.Element,
    kind: str,
    xyz: Sequence[float],
    rpy: Sequence[float] = NO_OFFSET,
    *,
    box_m: Sequence[float] | None = None,
    cylinder_m: tuple[float, float] | None = None,
    material: str | None = None,
) -> None:
    """Adds a `visual` or `collision` box (URDF x, y, z sizes) or cylinder (radius,
    length) to `link`."""
    shape = ET.SubElement(link, kind)
    add_origin(shape, xyz, rpy)
    geometry = ET.SubElement(shape, "geometry")
    if box_m is not None:
        ET.SubElement(geometry, "box", size=triple(box_m))
    else:
        radius_m, length_m = cylinder_m
        ET.SubElement(geometry, "cylinder", radius=text(radius_m), length=text(length_m))
    if material is not None:
        ET.SubElement(shape, "material", name=material)


def add_body_box(link: ET.Element, box: Box) -> None:
    length_m, height_m, width_m = box.size_m
    add_shape(
        link,
        "visual",
        repo_to_urdf(box.centre_m),
        # Raising the front end is a negative pitch about URDF's +Y (left).
        (0.0, -box.slope_rad, 0.0),
        box_m=(length_m, width_m, height_m),
        material=box.material,
    )


def add_chassis_collision(link: ET.Element, vehicle: Vehicle) -> None:
    """The config's body and roof boxes. The body is two boxes, so the underside chamfer
    at the nose and tail stays clear."""
    half_x, half_y, half_z = vehicle.half_extents_m
    rise_m, length_m = vehicle.chamfer_rise_m, vehicle.chamfer_length_m
    if rise_m == 0 or length_m == 0:
        rise_m = 0.0
    add_shape(
        link, "collision", (0, 0, rise_m / 2), box_m=(2 * half_x, 2 * half_z, 2 * half_y - rise_m)
    )
    if rise_m > 0:
        lower_m = (2 * (half_x - length_m), 2 * half_z, rise_m)
        add_shape(link, "collision", (0, 0, -half_y + rise_m / 2), box_m=lower_m)
    roof_x, roof_y, roof_z = vehicle.roof_half_extents_m
    add_shape(
        link, "collision", (0, 0, half_y + roof_y), box_m=(2 * roof_x, 2 * roof_z, 2 * roof_y)
    )


def add_wheel(
    robot: ET.Element, vehicle: Vehicle, model: CarModel, name: str, part: MassPart
) -> None:
    link = add_link(robot, f"wheel_{name}", part)
    radius_m, width_m = vehicle.wheel_radius_m, model.wheel_width_m
    add_shape(link, "visual", NO_OFFSET, AXLE_RPY, cylinder_m=(radius_m, width_m), material="tyre")
    rim_m = (model.rim_radius_m, width_m + 0.01)
    add_shape(link, "visual", NO_OFFSET, AXLE_RPY, cylinder_m=rim_m, material="rim")
    # A bar across the rim, so a turning wheel shows its spin.
    bar_m = (1.8 * model.rim_radius_m, width_m + 0.02, 0.045)
    add_shape(link, "visual", NO_OFFSET, box_m=bar_m, material="trim")
    add_shape(link, "collision", NO_OFFSET, AXLE_RPY, cylinder_m=(radius_m, width_m))


def corner_parts(
    vehicle: Vehicle, model: CarModel, name: str, mount_m: Vector
) -> dict[str, MassPart]:
    """The massed links of one wheel corner, by link name."""
    x, y, z = repo_to_urdf(mount_m)
    centre_m = (x, y, z - vehicle.suspension_rest_length_m)

    def hub(share: float) -> MassPart:
        mass_kg = share * model.hub_mass_kg
        inertia = cylinder_inertia(mass_kg, model.hub_radius_m, model.hub_width_m)
        return MassPart(mass_kg, centre_m, inertia)

    wheel_inertia = cylinder_inertia(
        model.wheel_mass_kg, vehicle.wheel_radius_m, model.wheel_width_m
    )
    wheel = MassPart(model.wheel_mass_kg, centre_m, wheel_inertia)
    # A front corner splits its hub between the part that slides and the part that steers.
    if name in FRONT_WHEELS:
        return {f"suspension_{name}": hub(0.5), f"knuckle_{name}": hub(0.5), f"wheel_{name}": wheel}
    return {f"suspension_{name}": hub(1.0), f"wheel_{name}": wheel}


def add_corner(
    robot: ET.Element,
    vehicle: Vehicle,
    model: CarModel,
    name: str,
    parts: dict[str, MassPart],
) -> None:
    """One wheel's chain: chassis → suspension → (front: knuckle →) wheel."""
    carrier = f"suspension_{name}"
    add_link(robot, carrier, parts[carrier])
    joint = add_joint(robot, carrier, "prismatic", ("chassis", carrier), parts[carrier].centre_m)
    # Positive is compression: the wheel moves up.
    travel_m = vehicle.suspension_max_travel_m
    force_n = vehicle.max_suspension_force_n
    # The config has no joint speed or torque ratings; these limits are ceilings.
    add_motion(joint, (0, 0, 1), (0, travel_m, force_n, vehicle.boost_max_speed_m_s))
    hub = carrier
    if name in FRONT_WHEELS:
        hub = f"knuckle_{name}"
        add_link(robot, hub, parts[hub])
        joint = add_joint(robot, f"steering_{name}", "revolute", (carrier, hub), NO_OFFSET)
        angle_rad = vehicle.max_steering_angle_rad
        torque_n_m = vehicle.friction_slip * force_n * vehicle.wheel_radius_m
        rate_rad_s = vehicle.max_steering_rate_rad_s
        add_motion(joint, (0, 0, 1), (-angle_rad, angle_rad, torque_n_m, rate_rad_s))
    add_wheel(robot, vehicle, model, name, parts[f"wheel_{name}"])
    joint = add_joint(robot, f"spin_{name}", "continuous", (hub, f"wheel_{name}"), NO_OFFSET)
    # Positive rolls the car forward.
    add_motion(joint, (0, 1, 0))


def add_nozzle(robot: ET.Element, nozzle: Nozzle) -> None:
    """A massless frame at the nozzle whose +X points along the push on the car."""
    x, y, z = repo_to_urdf(nozzle.direction)
    rpy = (0.0, math.atan2(-z, math.hypot(x, y)), math.atan2(y, x))
    add_link(robot, nozzle.name)
    add_joint(
        robot,
        f"{nozzle.name}_mount",
        "fixed",
        ("chassis", nozzle.name),
        repo_to_urdf(nozzle.position_m),
        rpy,
    )


def build_urdf(vehicle: Vehicle, model: CarModel, car: str = DEFAULT_CAR) -> str:
    """The URDF file's text."""
    if model.rim_radius_m >= vehicle.wheel_radius_m:
        raise ValueError("car_model.toml: wheel.rim_radius_m must be smaller than the tyre")
    robot = ET.Element("robot", name="nine_lives_car")
    # MuJoCo would otherwise merge the nozzle frames away and drop the visual shapes.
    compiler = ET.SubElement(ET.SubElement(robot, "mujoco"), "compiler")
    compiler.set("fusestatic", "false")
    compiler.set("discardvisual", "false")
    for name, rgba in COLOURS.items():
        ET.SubElement(ET.SubElement(robot, "material", name=name), "color", rgba=rgba)

    corners = {
        name: corner_parts(vehicle, model, name, mount_m)
        for name, mount_m in zip(WHEEL_NAMES, vehicle.mount_points_m, strict=True)
    }
    others = [part for parts in corners.values() for part in parts.values()]
    body = chassis_mass_part(vehicle, others)
    # The chassis frame is the whole car's centre of mass, so its own sits off it.
    chassis = add_link(robot, "chassis", body, body.centre_m)
    front_axle_m = max(mount[0] for mount in vehicle.mount_points_m)
    for box in body_boxes(front_axle_m + vehicle.wheel_radius_m):
        add_body_box(chassis, box)
    add_chassis_collision(chassis, vehicle)
    for name, parts in corners.items():
        add_corner(robot, vehicle, model, name, parts)
    for nozzle in vehicle.nozzles:
        add_nozzle(robot, nozzle)

    ET.indent(robot)
    command = "python -m ninelives.car_urdf"
    if car != DEFAULT_CAR:
        command += f" --car {car}"
    return (
        '<?xml version="1.0"?>\n'
        f"<!-- Generated by `{command}`; edit the configs, not this file. -->\n"
        f"{ET.tostring(robot, encoding='unicode')}\n"
    )


def generate(
    vehicle_path: Path | None = None,
    model_path: Path = CAR_MODEL_PATH,
    car: str = DEFAULT_CAR,
) -> str:
    """`car`'s URDF text, from `vehicle_path` if given instead of the car's own config."""
    vehicle = load_vehicle(vehicle_path or car_files(car).vehicle)
    return build_urdf(vehicle, load_car_model(model_path), car)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--car", choices=tuple(CARS), default=DEFAULT_CAR, help="which car")
    parser.add_argument("--out", type=Path, help="where to write the URDF (default: the car's)")
    args = parser.parse_args(argv)
    urdf = generate(car=args.car)
    out = args.out or car_files(args.car).urdf
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(urdf, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

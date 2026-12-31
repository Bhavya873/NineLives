"""The URDF car's look: our own low-poly body built from boxes, in the repo frame
(+X forward, +Y up, +Z right) with the origin at the centre of mass. It follows the game
car's outline and colours (web/src/render/car-shape.ts, car-mesh.ts) and stays inside
the collision boxes. Visual only: it has no mass and touches nothing."""

import math
from dataclasses import dataclass

Vector = tuple[float, float, float]
Point = tuple[float, float]  # (x forward, y up) on the side outline

COLOURS = {
    "paint": "0.878 0.329 0.184 1",
    "glass": "0.239 0.353 0.447 1",
    "trim": "0.137 0.149 0.169 1",
    "headlight": "1 0.95 0.816 1",
    "taillight": "1 0.188 0.125 1",
    "tyre": "0.106 0.106 0.106 1",
    "rim": "0.541 0.565 0.6 1",
}


@dataclass(frozen=True)
class Box:
    material: str
    centre_m: Vector
    size_m: Vector  # length (x), height (y), width (z)
    slope_rad: float = 0.0  # about the car's side axis; positive raises the front end


def span(material: str, x: Point, y: Point, half_width_m: float, z_m: float = 0.0) -> Box:
    """A level box covering `x` (rear, front) and `y` (bottom, top), centred on `z_m`."""
    centre_m = ((x[0] + x[1]) / 2, (y[0] + y[1]) / 2, z_m)
    return Box(material, centre_m, (x[1] - x[0], y[1] - y[0], 2 * half_width_m))


def slab(
    material: str,
    rear: Point,
    front: Point,
    depth_m: float,
    half_width_m: float,
    z_m: float = 0.0,
) -> Box:
    """A sloped box whose top face runs from `rear` to `front` on the side outline."""
    run_m, rise_m = front[0] - rear[0], front[1] - rear[1]
    slope_rad = math.atan2(rise_m, run_m)
    centre_m = (
        (rear[0] + front[0]) / 2 + math.sin(slope_rad) * depth_m / 2,
        (rear[1] + front[1]) / 2 - math.cos(slope_rad) * depth_m / 2,
        z_m,
    )
    size_m = (math.hypot(run_m, rise_m), depth_m, 2 * half_width_m)
    return Box(material, centre_m, size_m, slope_rad)


# Space between a tyre and the bumper behind or ahead of it.
ARCH_GAP_M = 0.04


def body_boxes(tyre_end_m: float) -> tuple[Box, ...]:
    """The body around wheels whose tyres reach `tyre_end_m` ahead of and behind the centre.

    The parts below y = 0.06 leave room for the wheels (|z| > 0.72). Past x = ±1.5 nothing
    reaches below y = -0.15, where the underside chamfer starts."""
    bumper_m = tyre_end_m + ARCH_GAP_M
    return (
        span("trim", (-1.5, 1.5), (-0.4, 0.06), 0.7),
        *(span("trim", (end - 0.15, end + 0.15), (-0.15, 0.06), 0.7) for end in (-1.65, 1.65)),
        *(span("paint", (-0.9, 0.9), (-0.32, 0.06), 0.1, side * 0.8) for side in (-1, 1)),
        *(span("trim", (-0.9, 0.9), (-0.4, -0.32), 0.1, side * 0.8) for side in (-1, 1)),
        span("paint", (bumper_m, 2.09), (-0.15, 0.06), 0.88),
        span("paint", (-2.09, -bumper_m), (-0.15, 0.06), 0.88),
        span("paint", (-2.09, 1.7), (0.06, 0.29), 0.9),
        slab("paint", (1.7, 0.29), (2.1, 0.06), 0.18, 0.88),
        span("glass", (-0.55, 0.0), (0.29, 0.47), 0.67),
        slab("glass", (0.0, 0.47), (0.8, 0.29), 0.17, 0.66),
        slab("glass", (-1.55, 0.29), (-0.55, 0.47), 0.17, 0.66),
        span("paint", (-0.57, 0.02), (0.47, 0.49), 0.6),
        # Lamps lie on the sloping nose, 1 cm proud of it.
        *(
            slab("headlight", (1.86, 0.208), (1.98, 0.139), 0.025, 0.17, side * 0.58)
            for side in (-1, 1)
        ),
        span("taillight", (-2.1, -2.07), (0.13, 0.165), 0.8),
        span("trim", (2.06, 2.1), (-0.12, -0.08), 0.42),
    )

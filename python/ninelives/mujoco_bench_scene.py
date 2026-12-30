"""Writes the scene the browser bench page (web/bench/) steps: the simulator's MJCF, with the
suspension springs set and a start keyframe of the car rolling on its wheels.

    PYTHONPATH=build/cpp/python python -m ninelives.mujoco_bench_scene

`Simulator` sets the springs before every step, so its scene text has none; here they get the
config's stiffness and compression damping, without the bump stop. Needs `ninelives_mujoco`
(CONTRIBUTING.md builds it) and, through `mujoco_drop`, `ninelives_sim`.
"""

import argparse
import tomllib
from pathlib import Path

import mujoco
import numpy as np

from ninelives.car_config import WHEEL_NAMES
from ninelives.mujoco_drop import new_simulator, read_config
from ninelives.sim_config import REPO_ROOT

SCENE_PATH = REPO_ROOT / "web" / "bench" / "car-scene.xml"
START_KEY = "start"
ROLL_SPEED_M_S = 10.0
# Long enough for the suspension to come to rest from the URDF's pose.
SETTLE_S = 3.0
# Above the resting height, so the car drops onto its wheels and never starts inside the ground.
SETTLE_HEIGHT_M = 0.65


def add_springs(spec: mujoco.MjSpec, vehicle: dict) -> None:
    """Sets each suspension actuator to `-stiffness * compression - damping * speed`."""
    wheels = vehicle["wheels"]
    mass_kg = vehicle["chassis"]["dry_mass_kg"]
    stiffness_n_m = wheels["suspension_stiffness_per_kg"] * mass_kg
    damping_n_s_m = wheels["suspension_compression_damping_per_kg"] * mass_kg
    for wheel in WHEEL_NAMES:
        actuator = spec.actuator(f"suspension_{wheel}")
        bias = np.zeros_like(actuator.biasprm)
        bias[1], bias[2] = -stiffness_n_m, -damping_n_s_m
        actuator.biasprm = bias


def rolling_start(model: mujoco.MjModel, wheel_radius_m: float) -> tuple[np.ndarray, np.ndarray]:
    """qpos and qvel of the car at rest on its wheels, then rolling forward along +X."""
    data = mujoco.MjData(model)
    root = model.joint("root")
    data.qpos[root.qposadr[0] + 2] = SETTLE_HEIGHT_M
    for _ in range(round(SETTLE_S / model.opt.timestep)):
        mujoco.mj_step(model, data)
    qpos = data.qpos.copy()
    # The settled car may have crept a little; every run starts above the origin.
    qpos[root.qposadr[0] : root.qposadr[0] + 2] = 0.0
    qvel = np.zeros(model.nv)
    qvel[root.dofadr[0]] = ROLL_SPEED_M_S
    for wheel in WHEEL_NAMES:
        spin = model.joint(f"spin_{wheel}")
        # A wheel rolling towards +X turns about +Y, whichever way the joint's axis points.
        qvel[spin.dofadr[0]] = spin.axis[1] * ROLL_SPEED_M_S / wheel_radius_m
    return qpos, qvel


def bench_scene() -> str:
    """The bench scene as MJCF text."""
    vehicle = tomllib.loads(read_config("vehicle.toml"))
    spec = mujoco.MjSpec.from_string(new_simulator().scene_xml())
    add_springs(spec, vehicle)
    qpos, qvel = rolling_start(spec.compile(), vehicle["wheels"]["radius_m"])
    spec.add_key(name=START_KEY, qpos=qpos, qvel=qvel)
    spec.compile()
    return spec.to_xml()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=SCENE_PATH, help="the MJCF file to write")
    args = parser.parse_args(argv)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(bench_scene(), encoding="utf-8")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()

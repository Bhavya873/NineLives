"""Drops the car in the MuJoCo simulator, lets PD fly it to its wheels and saves a video.

    PYTHONPATH=build/cpp/python python -m ninelives.mujoco_drop --out build/drop.webp

The simulator is `cpp/` (docs/adr/004; CONTRIBUTING.md says how to build it), PD is the
Rust controller from `ninelives_sim`. The video is an animated WebP. Needs OpenGL.
"""

import argparse
import math
from dataclasses import astuple, dataclass
from pathlib import Path

import mujoco
import ninelives_mujoco
from PIL import Image

import ninelives_sim
from ninelives.car_urdf import URDF_PATH
from ninelives.sim_config import CONFIGS_DIR

WIDTH_PX, HEIGHT_PX = 640, 360
# The controller runs at 60 Hz and the video at 30 frames per second.
PHYSICS_STEPS_PER_CONTROL_STEP = 2
PHYSICS_STEPS_PER_FRAME = 4
# The URDF importer's geom groups.
COLLISION_GROUP, VISUAL_GROUP = 0, 1


@dataclass(frozen=True)
class Drop:
    """How the car starts, and how long to watch it."""

    height_m: float = 12.0
    # About the car's forward axis: positive puts the right side down.
    roll_deg: float = 70.0
    # About the car's right axis: positive raises the nose.
    pitch_deg: float = -25.0
    duration_s: float = 6.0


def rotation_xyzw(roll_deg: float, pitch_deg: float) -> list[float]:
    """Pitch, then roll about the pitched car's nose, as a repo-frame quaternion."""
    half_roll, half_pitch = math.radians(roll_deg) / 2, math.radians(pitch_deg) / 2
    # Repo axes: roll is about +X, pitch about +Z.
    return [
        math.cos(half_pitch) * math.sin(half_roll),
        math.sin(half_pitch) * math.sin(half_roll),
        math.sin(half_pitch) * math.cos(half_roll),
        math.cos(half_pitch) * math.cos(half_roll),
    ]


def read_config(name: str) -> str:
    return (CONFIGS_DIR / name).read_text(encoding="utf-8")


def new_simulator() -> ninelives_mujoco.Simulator:
    """The MuJoCo simulator of the repo's car and configs."""
    return ninelives_mujoco.Simulator(
        urdf=URDF_PATH.read_text(encoding="utf-8"),
        vehicle_toml=read_config("vehicle.toml"),
        modes_toml=read_config("modes.toml"),
        scenarios_toml=read_config("scenarios.toml"),
    )


def fly(drop: Drop) -> tuple[ninelives_mujoco.Simulator, list[list[float]]]:
    """Runs the drop; returns the simulator at its end and MuJoCo's qpos per video frame."""
    if not all(math.isfinite(value) for value in astuple(drop)):
        raise ValueError(f"every value of the drop must be a finite number: {drop}")
    if drop.height_m <= 0 or drop.duration_s <= 0:
        raise ValueError("height and duration must be above zero")
    vehicle_toml, modes_toml = read_config("vehicle.toml"), read_config("modes.toml")
    sim = new_simulator()
    pd = ninelives_sim.PdController(
        vehicle_toml, modes_toml, read_config("controllers.toml"), "realistic"
    )
    sim.place([0.0, drop.height_m, 0.0], rotation_xyzw(drop.roll_deg, drop.pitch_deg))
    throttles = [0.0] * len(ninelives_sim.nozzle_names())
    frames = [sim.qpos()]
    for step in range(round(drop.duration_s / ninelives_mujoco.PHYSICS_DT_S)):
        if step % PHYSICS_STEPS_PER_CONTROL_STEP == 0:
            state = sim.car_state()
            throttles = pd.throttles(
                state.gravity_dir_body,
                state.angular_velocity_body_rad_s,
                state.linear_velocity_body_m_s,
                state.height_m,
                state.wheel_contact,
                state.mode_thrust_scale,
                state.tank_gate,
            )
        sim.step(throttles)
        if (step + 1) % PHYSICS_STEPS_PER_FRAME == 0:
            frames.append(sim.qpos())
    return sim, frames


def render_model(scene_xml: str) -> mujoco.MjModel:
    """The simulator's scene with a sky, a light and a tiled floor to see motion against."""
    spec = mujoco.MjSpec.from_string(scene_xml)
    spec.visual.global_.offwidth = WIDTH_PX
    spec.visual.global_.offheight = HEIGHT_PX
    spec.visual.headlight.ambient = [0.35, 0.35, 0.35]
    spec.visual.headlight.diffuse = [0.4, 0.4, 0.4]
    sun = mujoco.mjtLightType.mjLIGHT_DIRECTIONAL
    spec.worldbody.add_light(type=sun, pos=[3, -4, 8], dir=[-0.3, 0.4, -0.86])
    spec.stat.extent = 12  # sizes the shadow map around the car
    spec.add_texture(
        name="sky",
        type=mujoco.mjtTexture.mjTEXTURE_SKYBOX,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_FLAT,
        rgb1=[0.62, 0.74, 0.86],
        rgb2=[0.62, 0.74, 0.86],
        width=64,
        height=384,
    )
    spec.add_texture(
        name="tiles",
        type=mujoco.mjtTexture.mjTEXTURE_2D,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_CHECKER,
        rgb1=[0.82, 0.82, 0.78],
        rgb2=[0.62, 0.62, 0.58],
        width=256,
        height=256,
    )
    floor = spec.add_material(name="floor", texrepeat=[0.25, 0.25], texuniform=True)
    textures = [""] * mujoco.mjtTextureRole.mjNTEXROLE
    textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = "tiles"
    floor.textures = textures
    ground = spec.geom("ground")
    ground.material = "floor"
    ground.size = [60, 60, 1]
    ground.group = VISUAL_GROUP
    return spec.compile()


def render(scene_xml: str, frames: list[list[float]]) -> list[Image.Image]:
    """One picture per qpos, from a camera that follows the car."""
    model = render_model(scene_xml)
    data = mujoco.MjData(model)
    camera = mujoco.MjvCamera()
    camera.distance, camera.azimuth, camera.elevation = 11.0, 60.0, -10.0
    visual_only = mujoco.MjvOption()
    visual_only.geomgroup[COLLISION_GROUP] = 0
    pictures = []
    with mujoco.Renderer(model, HEIGHT_PX, WIDTH_PX) as renderer:
        for qpos in frames:
            data.qpos[:] = qpos
            mujoco.mj_forward(model, data)
            camera.lookat = [qpos[0], qpos[1], max(qpos[2], 1.5)]
            renderer.update_scene(data, camera, visual_only)
            pictures.append(Image.fromarray(renderer.render()))
    return pictures


def save_video(pictures: list[Image.Image], path: Path) -> None:
    """An endlessly looping animated WebP at the simulated speed."""
    if path.suffix.lower() != ".webp":
        raise ValueError(f"the video must be a .webp file, not {path.name}")
    frame_ms = 1000 * PHYSICS_STEPS_PER_FRAME * ninelives_mujoco.PHYSICS_DT_S
    path.parent.mkdir(parents=True, exist_ok=True)
    pictures[0].save(
        path, save_all=True, append_images=pictures[1:], duration=round(frame_ms), loop=0
    )


def main(argv: list[str] | None = None) -> None:
    defaults = Drop()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="the .webp file to write")
    parser.add_argument("--height-m", type=float, default=defaults.height_m)
    parser.add_argument("--roll-deg", type=float, default=defaults.roll_deg)
    parser.add_argument("--pitch-deg", type=float, default=defaults.pitch_deg)
    parser.add_argument("--duration-s", type=float, default=defaults.duration_s)
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".webp":
        parser.error("--out must end in .webp")
    drop = Drop(args.height_m, args.roll_deg, args.pitch_deg, args.duration_s)
    try:
        sim, frames = fly(drop)
    except ValueError as error:
        parser.error(str(error))
    save_video(render(sim.scene_xml(), frames), args.out)
    state = sim.car_state()
    print(
        f"{args.out}: {len(frames)} frames; at the end {sum(state.wheel_contact)} wheels down, "
        f"up alignment {-state.gravity_dir_body[1]:.3f}, air used {sim.air_used_kg:.1f} kg"
    )


if __name__ == "__main__":
    main()

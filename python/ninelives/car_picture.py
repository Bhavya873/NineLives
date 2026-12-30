"""Renders the committed car URDF to a PNG with MuJoCo.

    python -m ninelives.car_picture

Needs OpenGL, so it is run by hand, not in CI. The light, camera and image size are
added here; the URDF holds only the car.
"""

import argparse
from pathlib import Path

import mujoco
from PIL import Image

from ninelives.car_urdf import URDF_PATH
from ninelives.sim_config import REPO_ROOT

PICTURE_PATH = REPO_ROOT / "docs" / "images" / "car-urdf.png"
WIDTH_PX, HEIGHT_PX = 1200, 500
# The URDF importer's geom groups: 0 collision, 1 visual.
COLLISION_GROUP = 0


def load_scene(urdf_path: Path) -> mujoco.MjModel:
    """The car with a light and room for a picture of WIDTH_PX by HEIGHT_PX."""
    spec = mujoco.MjSpec.from_file(str(urdf_path))
    spec.visual.global_.offwidth = WIDTH_PX
    spec.visual.global_.offheight = HEIGHT_PX
    spec.visual.headlight.ambient = [0.35, 0.35, 0.35]
    spec.visual.headlight.diffuse = [0.4, 0.4, 0.4]
    spec.worldbody.add_light(pos=[3, 4, 5], dir=[-3, -4, -5])
    spec.add_texture(
        name="sky",
        type=mujoco.mjtTexture.mjTEXTURE_SKYBOX,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_FLAT,
        rgb1=[0.86, 0.88, 0.9],
        rgb2=[0.86, 0.88, 0.9],
        width=64,
        height=384,
    )
    return spec.compile()


def camera(azimuth_deg: float, elevation_deg: float) -> mujoco.MjvCamera:
    view = mujoco.MjvCamera()
    view.lookat = [0.0, 0.0, -0.1]
    view.distance = 5.8
    view.azimuth = azimuth_deg
    view.elevation = elevation_deg
    return view


def visual_only() -> mujoco.MjvOption:
    option = mujoco.MjvOption()
    option.geomgroup[COLLISION_GROUP] = 0
    return option


def render(urdf_path: Path) -> Image.Image:
    """A front-left view above a level left side view."""
    model = load_scene(urdf_path)
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    picture = Image.new("RGB", (WIDTH_PX, 2 * HEIGHT_PX))
    with mujoco.Renderer(model, HEIGHT_PX, WIDTH_PX) as renderer:
        for row, view in enumerate((camera(-140, -22), camera(-90, 0))):
            renderer.update_scene(data, view, visual_only())
            picture.paste(Image.fromarray(renderer.render()), (0, row * HEIGHT_PX))
    return picture


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--urdf", type=Path, default=URDF_PATH)
    parser.add_argument("--out", type=Path, default=PICTURE_PATH)
    args = parser.parse_args(argv)
    if not args.urdf.is_file():
        parser.error(f"no URDF at {args.urdf}; make it with `python -m ninelives.car_urdf`")
    picture = render(args.urdf)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    picture.save(args.out)


if __name__ == "__main__":
    main()

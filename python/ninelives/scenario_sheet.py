"""Draws a contact sheet of the generated scenarios (docs/EXPERIMENTS.md, "The generated
scenarios"): one row per obstacle, one column per difficulty band of
configs/save_planner.toml, each tile captioned with its seed, difficulty, obstacle and
variation.

    python -m ninelives.scenario_sheet
    python -m ninelives.scenario_sheet --obstacles ramp kicker --out build/two.png

A tile shows the first seed from `--first-seed` that draws its obstacle and variation at that
difficulty, the variations taking turns across the columns. It draws the car where it starts,
the course's solids and each plate and slippery patch, which have no solid, as a coloured
rectangle. Needs OpenGL, so it is run by hand, not in CI.
"""

import argparse
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mujoco
from PIL import Image, ImageDraw, ImageFont

from ninelives.car_picture import visual_only
from ninelives.save_config import MODES, load_planner_config, require
from ninelives.scenario_count import at_difficulty
from ninelives.scenario_report import PD_SEEDS, catalogue, require_pd_seeds, variations_off
from ninelives.sim_config import CARS, REPO_ROOT, SimInputs, load_sim_config
from ninelives.train_config import SCENARIO_STAGE
from ninelives_sim import MujocoEval

SHEET_PATH = REPO_ROOT / "docs" / "images" / "generated-scenarios.png"
TILE_WIDTH_PX, VIEW_HEIGHT_PX, CAPTION_HEIGHT_PX = 440, 260, 44
TILE_HEIGHT_PX = VIEW_HEIGHT_PX + CAPTION_HEIGHT_PX
# Seeds drawn at a time, and the most looked through for one difficulty's tiles.
DRAWN_AT_ONCE, MOST_DRAWN = 200, 2000
# A plate's size (crates/nl-rules/src/course_build.rs KICK_PLATE_LENGTH_M, LANE_WIDTH_M).
PLATE_LENGTH_M, PLATE_WIDTH_M = 4.0, 16.0
PLATE_RGBA = {"flip_plate": (0.16, 0.42, 0.85, 1.0), "kick_plate": (0.82, 0.16, 0.45, 1.0)}
PATCH_RGBA = (0.35, 0.78, 0.9, 1.0)
SOLID_RGBA = (0.92, 0.66, 0.24, 1.0)
# Course geoms; `visual_only` hides group 0, the car's collision shapes.
SCENE_GROUP = 2
# The camera looks ahead from behind the car and to its right.
CAMERA_AZIMUTH_DEG, CAMERA_ELEVATION_DEG = 38.0, -13.0


@dataclass(frozen=True)
class Tile:
    seed: int
    difficulty: float
    obstacle: str
    variation: str
    obstacle_name: str
    variation_name: str
    # The scenario file, as the seed draws it.
    scenario: str

    def caption(self) -> tuple[str, str]:
        return (
            f"{self.obstacle_name} · {self.variation_name}",
            f"seed {self.seed} · difficulty {self.difficulty:g}",
        )


def wanted_variations(obstacles_toml: str, column: int) -> list[tuple[str, str]]:
    """Each obstacle's variation for the tile in `column`, among those switched on."""
    off = {(obstacle, variation) for obstacle, variation, _ in variations_off(obstacles_toml)}
    wanted = []
    for obstacle, table in catalogue(obstacles_toml).items():
        switched_on = [name for name in table["variations"] if (obstacle, name) not in off]
        if switched_on:
            wanted.append((obstacle, switched_on[column % len(switched_on)]))
    return wanted


def first_scenarios(
    config_json: str, first_seed: int, wanted: list[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """The first scenario from `first_seed` of each (obstacle, variation) in `wanted`."""
    found: dict[tuple[str, str], str] = {}
    stop = min(first_seed + MOST_DRAWN, PD_SEEDS.stop)
    for start in range(first_seed, stop, DRAWN_AT_ONCE):
        count = min(DRAWN_AT_ONCE, stop - start)
        for text in MujocoEval("off", config_json, count, start, None).scenario_jsons():
            scenario = json.loads(text)
            key = (scenario["obstacle"], scenario["variation"])
            if key in wanted:
                found.setdefault(key, text)
        if len(found) == len(wanted):
            return found
    missing = sorted(set(wanted) - set(found))
    raise ValueError(f"no seed from {first_seed} to {stop - 1} draws {missing}")


def require_drawable(obstacles_toml: str, chosen: list[str]) -> None:
    """Refuses an obstacle the catalogue lacks or has switched off."""
    on = {obstacle for obstacle, _ in wanted_variations(obstacles_toml, 0)}
    unknown = sorted(set(chosen) - on)
    require(
        not unknown,
        f"--obstacles: {', '.join(unknown)} not switched on in obstacles.toml; "
        f"those that are: {', '.join(sorted(on))}",
    )


def pick_tiles(
    inputs: SimInputs, mode: str, first_seed: int, chosen: list[str] | None = None
) -> list[Tile]:
    """The sheet's tiles, row by row: of every obstacle, or of those `chosen`."""
    require_pd_seeds(first_seed, 1)
    if chosen is not None:
        require_drawable(inputs.obstacles_toml, chosen)
    tables = catalogue(inputs.obstacles_toml)
    columns = []
    for column, difficulty in enumerate(load_planner_config().difficulty_bands):
        banded = at_difficulty(inputs, difficulty)
        config_json = load_sim_config(mode, SCENARIO_STAGE, inputs=banded)
        wanted = [
            (obstacle, variation)
            for obstacle, variation in wanted_variations(inputs.obstacles_toml, column)
            if chosen is None or obstacle in chosen
        ]
        scenarios = first_scenarios(config_json, first_seed, wanted)
        columns.append(
            [
                Tile(
                    json.loads(scenarios[obstacle, variation])["seed"],
                    difficulty,
                    obstacle,
                    variation,
                    tables[obstacle]["name"],
                    tables[obstacle]["variations"][variation]["name"],
                    scenarios[obstacle, variation],
                )
                for obstacle, variation in wanted
            ]
        )
    return [tile for row in zip(*columns, strict=True) for tile in row]


def to_mujoco(repo: list[float]) -> list[float]:
    """cpp/include/ninelives/frames.hpp: the repo is +Y up, MuJoCo +Z up."""
    x, y, z = repo
    return [x, -z, y]


def to_mujoco_quat(xyzw: list[float]) -> list[float]:
    """A repo quaternion (x, y, z, w) as MuJoCo's (w, x, y, z)."""
    return [xyzw[3], *to_mujoco(xyzw[:3])]


def flat_marker(
    piece: dict[str, Any], length_m: float, width_m: float, rgba: tuple[float, ...]
) -> dict[str, Any]:
    """A flat box that starts at the piece's `pos` and runs along its heading."""
    yaw = math.radians(piece.get("yaw", 0.0))
    x, y, z = piece["pos"]
    ahead = length_m / 2
    return {
        "pos": to_mujoco([x + ahead * math.cos(yaw), y, z - ahead * math.sin(yaw)]),
        "quat": [math.cos(yaw / 2), 0.0, 0.0, math.sin(yaw / 2)],
        "size": [length_m / 2, width_m / 2, 0.02],
        "rgba": rgba,
    }


def markers(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """A flat box over each plate and slippery patch of a scenario."""
    found = []
    for piece in scenario["course"]["pieces"]:
        if piece["type"] == "kick_plate":
            rgba = PLATE_RGBA[scenario["obstacle"]]
            found.append(flat_marker(piece, PLATE_LENGTH_M, PLATE_WIDTH_M, rgba))
        elif piece["type"] == "slippery_patch":
            found.append(flat_marker(piece, piece["length"], piece["width"], PATCH_RGBA))
    return found


def add_course(spec: mujoco.MjSpec, config_json: str, scenario: str) -> list[float]:
    """Adds the course's solids to `spec`; returns the car's start (position, quaternion) as
    the simulator places it."""
    flights = MujocoEval.from_scenarios("off", config_json, [("tile", scenario)])
    _, poses, _, _, courses, _, _ = flights.placements()
    for _, boxes, hulls, _ in courses:
        for box in boxes:
            spec.worldbody.add_geom(
                type=mujoco.mjtGeom.mjGEOM_BOX,
                pos=to_mujoco(box[0:3]),
                quat=to_mujoco_quat(box[6:10]),
                size=[box[3], box[5], box[4]],
                rgba=SOLID_RGBA,
                group=SCENE_GROUP,
            )
        for number, points in enumerate(hulls):
            name = f"hull_{number}"
            spec.add_mesh(name=name, uservert=[v for p in points for v in to_mujoco(p)])
            spec.worldbody.add_geom(
                type=mujoco.mjtGeom.mjGEOM_MESH,
                meshname=name,
                rgba=SOLID_RGBA,
                group=SCENE_GROUP,
            )
    return [float(value) for value in poses[0][:7]]


def add_sky_floor_and_lights(spec: mujoco.MjSpec) -> None:
    spec.visual.global_.offwidth = TILE_WIDTH_PX
    spec.visual.global_.offheight = VIEW_HEIGHT_PX
    spec.visual.headlight.ambient = [0.4, 0.4, 0.4]
    spec.visual.headlight.diffuse = [0.15, 0.15, 0.15]
    spec.worldbody.add_light(
        pos=[0, -20, 20], dir=[0.75, 0.35, -0.55], type=mujoco.mjtLightType.mjLIGHT_DIRECTIONAL
    )
    spec.add_texture(
        name="sky",
        type=mujoco.mjtTexture.mjTEXTURE_SKYBOX,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_FLAT,
        rgb1=[0.86, 0.88, 0.9],
        rgb2=[0.86, 0.88, 0.9],
        width=64,
        height=384,
    )
    spec.add_texture(
        name="floor",
        type=mujoco.mjtTexture.mjTEXTURE_2D,
        builtin=mujoco.mjtBuiltin.mjBUILTIN_CHECKER,
        rgb1=[0.55, 0.58, 0.6],
        rgb2=[0.62, 0.65, 0.67],
        width=256,
        height=256,
    )
    material = spec.add_material(name="floor", texrepeat=[0.2, 0.2], texuniform=True)
    material.textures[mujoco.mjtTextureRole.mjTEXROLE_RGB] = "floor"
    spec.worldbody.add_geom(
        type=mujoco.mjtGeom.mjGEOM_PLANE, size=[0, 0, 1], material="floor", group=SCENE_GROUP
    )


def build_scene(inputs: SimInputs, mode: str, tile: Tile) -> mujoco.MjModel:
    """The tile's car at its start on its course."""
    banded = at_difficulty(inputs, tile.difficulty)
    config_json = load_sim_config(mode, SCENARIO_STAGE, inputs=banded)
    spec = mujoco.MjSpec.from_string(inputs.urdf)
    add_sky_floor_and_lights(spec)
    start = add_course(spec, config_json, tile.scenario)
    for marker in markers(json.loads(tile.scenario)):
        spec.worldbody.add_geom(type=mujoco.mjtGeom.mjGEOM_BOX, group=SCENE_GROUP, **marker)
    chassis = spec.body("chassis")
    chassis.pos = to_mujoco(start[:3])
    chassis.quat = to_mujoco_quat(start[3:])
    return spec.compile()


def camera(tile: Tile) -> mujoco.MjvCamera:
    """A view with the car in front and the first piece beyond it."""
    scenario = json.loads(tile.scenario)
    car_x, car_y, _ = to_mujoco(scenario["start"]["position_m"])
    piece_x, piece_y, _ = to_mujoco(scenario["course"]["pieces"][0]["pos"])
    # From the car to a few metres into the first piece.
    reach_x = piece_x + 6.0 - car_x
    view = mujoco.MjvCamera()
    view.lookat = [car_x + 0.45 * reach_x, (car_y + piece_y) / 2, 0.5]
    view.distance = 9.0 + 0.7 * reach_x
    view.azimuth = CAMERA_AZIMUTH_DEG
    view.elevation = CAMERA_ELEVATION_DEG
    return view


def render_view(inputs: SimInputs, mode: str, tile: Tile) -> Image.Image:
    model = build_scene(inputs, mode, tile)
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    with mujoco.Renderer(model, VIEW_HEIGHT_PX, TILE_WIDTH_PX) as renderer:
        renderer.update_scene(data, camera(tile), visual_only())
        return Image.fromarray(renderer.render())


def contact_sheet(
    tiles: list[Tile], columns: int, draw_view: Callable[[Tile], Image.Image]
) -> Image.Image:
    """`tiles` row by row in `columns` columns, each view above its caption."""
    rows = math.ceil(len(tiles) / columns)
    sheet = Image.new("RGB", (columns * TILE_WIDTH_PX, rows * TILE_HEIGHT_PX), "white")
    pen = ImageDraw.Draw(sheet)
    name_font, seed_font = ImageFont.load_default(17), ImageFont.load_default(14)
    for number, tile in enumerate(tiles):
        left = (number % columns) * TILE_WIDTH_PX
        top = (number // columns) * TILE_HEIGHT_PX
        sheet.paste(draw_view(tile), (left, top))
        names, seed = tile.caption()
        pen.text((left + 8, top + VIEW_HEIGHT_PX + 3), names, fill="black", font=name_font)
        pen.text((left + 8, top + VIEW_HEIGHT_PX + 24), seed, fill=(80, 80, 80), font=seed_font)
        pen.rectangle(
            (left, top, left + TILE_WIDTH_PX - 1, top + TILE_HEIGHT_PX - 1), outline="white"
        )
    return sheet


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--car", choices=tuple(CARS), default="reported")
    parser.add_argument("--mode", choices=MODES, default="realistic")
    parser.add_argument("--first-seed", type=int, default=PD_SEEDS.start)
    parser.add_argument(
        "--obstacles", nargs="+", help="draw only these, into an --out of their own"
    )
    parser.add_argument("--out", type=Path, default=SHEET_PATH)
    args = parser.parse_args(argv)
    try:
        require(args.out.suffix == ".png", "--out must be a .png file")
        require(
            args.obstacles is None or args.out.resolve() != SHEET_PATH,
            "--obstacles needs an --out other than the contact sheet",
        )
        inputs = SimInputs.read(args.car)
        tiles = pick_tiles(inputs, args.mode, args.first_seed, args.obstacles)
        columns = len(load_planner_config().difficulty_bands)
        sheet = contact_sheet(tiles, columns, lambda tile: render_view(inputs, args.mode, tile))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(args.out, optimize=True)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    except mujoco.FatalError as error:
        parser.exit(1, f"cannot draw the sheet (it needs OpenGL): {error}\n")


if __name__ == "__main__":
    main()

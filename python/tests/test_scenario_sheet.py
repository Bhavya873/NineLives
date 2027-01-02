"""The contact sheet of the generated scenarios (`ninelives.scenario_sheet`). Nothing here
draws with OpenGL. Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo
job."""

import json
import math
import re
from collections import Counter

import numpy as np
import pytest
from PIL import Image

from ninelives.sim_config import REPO_ROOT, SimInputs
from ninelives.toml_edit import set_toml_value

pytest.importorskip("ninelives_mujoco")
mujoco = pytest.importorskip("mujoco")

from ninelives import scenario_sheet  # noqa: E402

INPUTS = SimInputs.read("reported")
FIRST_SEED = scenario_sheet.PD_SEEDS.start
NAMES = {
    "Ramp",
    "Kicker",
    "Flip plate",
    "Kick plate",
    "Half-pipe",
    "Table top",
    "Slippery patch",
    "Split-grip road",
}


@pytest.fixture(scope="module")
def tiles() -> list:
    return scenario_sheet.pick_tiles(INPUTS, "realistic", FIRST_SEED)


def test_the_sheet_shows_every_obstacle_at_every_difficulty(tiles):
    assert len(tiles) == 32
    assert {tile.obstacle_name for tile in tiles} == NAMES
    assert Counter(tile.difficulty for tile in tiles) == {0.25: 8, 0.5: 8, 0.75: 8, 1.0: 8}
    assert all(tile.seed in scenario_sheet.PD_SEEDS for tile in tiles)
    for tile in tiles:
        scenario = json.loads(tile.scenario)
        drawn = (scenario["seed"], scenario["difficulty"])
        assert drawn == (tile.seed, tile.difficulty)
        assert (scenario["obstacle"], scenario["variation"]) == (tile.obstacle, tile.variation)
    assert scenario_sheet.pick_tiles(INPUTS, "realistic", FIRST_SEED) == tiles


def test_a_tile_is_captioned_with_its_seed_difficulty_obstacle_and_variation(tiles):
    (tile,) = [t for t in tiles if t.obstacle == "halfpipe" and t.difficulty == 0.5]

    assert tile.caption() == (
        "Half-pipe · Off-centre",
        f"seed {tile.seed} · difficulty 0.5",
    )


def test_the_columns_take_turns_among_the_variations_that_are_on():
    text = set_toml_value(INPUTS.obstacles_toml, "ramp.variations.turned.enabled", False)

    ramps = [dict(scenario_sheet.wanted_variations(text, column))["ramp"] for column in range(3)]
    plates = [
        dict(scenario_sheet.wanted_variations(text, column))["flip_plate"] for column in range(6)
    ]

    assert ramps == ["straight", "two", "straight"]
    assert "flat_spin" not in plates


def test_a_seed_block_without_a_wanted_variation_is_named():
    last = scenario_sheet.PD_SEEDS.stop - 1

    with pytest.raises(ValueError, match=f"no seed from {last} to {last} draws"):
        scenario_sheet.pick_tiles(INPUTS, "realistic", last)


def test_each_plate_and_patch_is_marked_and_nothing_else_is(tiles):
    for tile in tiles:
        scenario = json.loads(tile.scenario)
        markers = scenario_sheet.markers(scenario)
        flat = [
            p for p in scenario["course"]["pieces"] if p["type"] in ("kick_plate", "slippery_patch")
        ]
        assert len(markers) == len(flat)
        if tile.obstacle in ("flip_plate", "kick_plate"):
            assert markers
            assert {m["rgba"] for m in markers} == {scenario_sheet.PLATE_RGBA[tile.obstacle]}
        elif tile.obstacle in ("slippery_patch", "split_grip_road"):
            assert markers
            assert {m["rgba"] for m in markers} == {scenario_sheet.PATCH_RGBA}
        else:
            assert markers == []


def test_a_patch_marker_covers_the_patch():
    piece = {"type": "slippery_patch", "pos": [10.0, 0.0, 3.0], "length": 8.0, "width": 2.0}

    (marker,) = scenario_sheet.markers(
        {"obstacle": "split_grip_road", "course": {"pieces": [piece]}}
    )

    assert marker["pos"] == pytest.approx([14.0, -3.0, 0.0])
    assert marker["size"] == pytest.approx([4.0, 1.0, 0.02])


def test_only_the_chosen_obstacles_are_drawn(tiles):
    chosen = ["slippery_patch", "split_grip_road"]

    picked = scenario_sheet.pick_tiles(INPUTS, "realistic", FIRST_SEED, chosen)

    assert picked == [tile for tile in tiles if tile.obstacle in chosen]
    assert {tile.variation for tile in picked} == {
        "one",
        "several",
        "before_ramp",
        "one_side",
        "sides_swap",
        "slippery_middle",
    }


def test_a_plate_marker_runs_along_the_plate_s_heading():
    piece = {"type": "kick_plate", "pos": [10.0, 0.0, 3.0], "yaw": 90.0}

    (marker,) = scenario_sheet.markers({"obstacle": "kick_plate", "course": {"pieces": [piece]}})

    # A yaw of 90 degrees heads the repo's -Z, which is MuJoCo's +Y.
    assert marker["pos"] == pytest.approx([10.0, -3.0 + 2.0, 0.0])
    assert marker["quat"] == pytest.approx([math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)])


def test_the_plate_size_is_the_course_s():
    rust = (REPO_ROOT / "crates" / "nl-rules" / "src" / "course_build.rs").read_text()

    for name, value in (
        ("KICK_PLATE_LENGTH_M", scenario_sheet.PLATE_LENGTH_M),
        ("LANE_WIDTH_M", scenario_sheet.PLATE_WIDTH_M),
    ):
        found = re.search(rf"const {name}: f32 = ([\d.]+);", rust)
        assert found and float(found[1]) == value


def test_a_scene_puts_the_car_at_its_start_on_the_course(tiles):
    (tile,) = [t for t in tiles if t.obstacle == "ramp" and t.difficulty == 1.0]

    model = scenario_sheet.build_scene(INPUTS, "realistic", tile)

    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    start = json.loads(tile.scenario)["start"]
    np.testing.assert_allclose(
        data.body("chassis").xpos, scenario_sheet.to_mujoco(start["position_m"]), atol=1e-5
    )
    # The ramp's solids reach from its `pos` along the lane and up from the floor.
    ramp = json.loads(tile.scenario)["course"]["pieces"][0]
    hulls = [g for g in range(model.ngeom) if model.geom_type[g] == mujoco.mjtGeom.mjGEOM_MESH]
    hulls = [g for g in hulls if model.geom_group[g] == scenario_sheet.SCENE_GROUP]
    assert hulls
    assert min(data.geom_xpos[g][0] for g in hulls) > ramp["pos"][0]
    assert max(data.geom_xpos[g][2] for g in hulls) > 0.0


def test_the_sheet_lays_the_tiles_out_in_rows(tiles):
    drawn = []

    def view(tile):
        drawn.append(tile)
        size = (scenario_sheet.TILE_WIDTH_PX, scenario_sheet.VIEW_HEIGHT_PX)
        return Image.new("RGB", size, "red")

    sheet = scenario_sheet.contact_sheet(tiles, 4, view)

    assert drawn == tiles
    assert sheet.size == (4 * scenario_sheet.TILE_WIDTH_PX, 8 * scenario_sheet.TILE_HEIGHT_PX)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--out", "sheet.jpg"], "must be a .png file"),
        (["--first-seed", "30000000"], "20610000 to 20619999 only"),
        (["--obstacles", "ramp"], "needs an --out other than the contact sheet"),
        (["--obstacles", "ice", "--out", "ice.png"], "ice not switched on"),
    ],
)
def test_the_command_refuses_a_bad_argument(capsys, arguments, message):
    with pytest.raises(SystemExit):
        scenario_sheet.main(arguments)

    assert message in capsys.readouterr().err

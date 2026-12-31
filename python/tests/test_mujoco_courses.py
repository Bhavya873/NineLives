"""Courses and Stage F in the MuJoCo batch: the ground the controller sees is the ground
MuJoCo collides with, the plate pushes the car once, and what the batch cannot take is
refused. Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import json
import os

import numpy as np
import pytest

from ninelives.recording import RecordRequest, parse_choice
from ninelives.sim_config import load_sim_config
from ninelives_sim import (
    MujocoEval,
    mujoco_command_fields,
    mujoco_row_fields,
    obs_spec,
)

pytest.importorskip("ninelives_mujoco")
mujoco = pytest.importorskip("mujoco")

from ninelives.mujoco_batch import MujocoCars, run_mujoco_eval  # noqa: E402

# The car starts on a parked car's roof, drives off it, up the ramp and over a second row.
RAMP_AND_BOXES = [
    {"type": "car_row", "pos": [-2.25, 0, 0], "count": 1, "height": 1.2},
    {"type": "ramp", "pos": [20, 0, 0], "length": 12, "width": 10, "angle_deg": 18},
    {"type": "car_row", "pos": [45, 0, 0], "count": 2, "height": 1.2},
]
# The flip plate's presets and the plain car (configs/pieces.json, vehicle.toml).
CAR_MASS_KG = 1800.0


def course_json(pieces: list[dict], start_height_m: float = 0.7) -> str:
    return json.dumps(
        {
            "version": 1,
            "name": "test",
            "start": {"pos": [0, start_height_m, 0]},
            "bounds": {"min": [-20, -20, -30], "max": [300, 60, 30]},
            "pieces": pieces,
        }
    )


def field(rows: np.ndarray, layout: list[tuple[str, int]], name: str) -> np.ndarray:
    """One field of each row."""
    names = [field_name for field_name, _ in layout]
    ends = np.cumsum([width for _, width in layout])
    index = names.index(name)
    return rows[:, ends[index] - layout[index][1] : ends[index]]


class MujocoGround:
    """The world of one car of a batch, loaded into Python's MuJoCo to cast rays in."""

    def __init__(self, cars: MujocoCars, car: int) -> None:
        self.model = mujoco.MjModel.from_xml_string(cars.batch.scene_xml(car))
        self.data = mujoco.MjData(self.model)
        # The car itself far out of every ray's way, so they meet the world only.
        self.data.qpos[:3] = (1e4, 1e4, 1e4)
        mujoco.mj_forward(self.model, self.data)

    def distance_down_m(self, point_m: np.ndarray) -> float:
        """From `point_m` (repo axes, +Y up) to the first shape below; -1 if none."""
        x, y, z = point_m
        hit = np.zeros(1, np.int32)
        return mujoco.mj_ray(
            self.model,
            self.data,
            np.array([x, -z, y]),
            np.array([0.0, 0.0, -1.0]),
            None,
            True,
            -1,
            hit,
        )


def nose(rotation_xyzw: np.ndarray) -> np.ndarray:
    x, y, z, w = rotation_xyzw
    return np.array([1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)])


def test_the_ground_the_controller_sees_is_the_ground_mujoco_has():
    """Height and terrain probes come from the Rust copy of the course. Both copies are
    built from the same corners, so they differ by single-precision rounding over tens of
    metres and by the digits MJCF text keeps: well inside 1 mm."""
    tolerance_m = 1e-3
    names = [spec["name"] for spec in obs_spec()]
    height_at = names.index("height")
    probes = {
        float(name.split(".")[1][:-1]): names.index(name) for name in names if "probe" in name
    }
    height_cap_m = obs_spec()[height_at]["high"]
    probe_cap_m = obs_spec()[probes[2.0]]["high"]
    config = load_sim_config(stage="F", widened=False)
    flights = MujocoEval("off", config, 1, 0, course_json=course_json(RAMP_AND_BOXES, 1.9))
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    ground = MujocoGround(cars, 0)
    layout = mujoco_row_fields()
    heights_m = []
    ground_under_m = []

    while flights.stepping():
        commands, active = flights.begin_physics_step()
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
        observation = flights.observations()[0]
        position = field(cars.rows, layout, "position_m")[0].astype(float)
        heading = nose(field(cars.rows, layout, "rotation_xyzw")[0]) * (1.0, 0.0, 1.0)
        heading /= np.linalg.norm(heading)

        down = ground.distance_down_m(position)
        expected = height_cap_m if down < 0 else min(down, height_cap_m)
        assert observation[height_at] == pytest.approx(expected, abs=tolerance_m)
        heights_m.append(expected)
        ground_under_m.append(position[1] - down)
        for ahead_m, index in probes.items():
            start = position + heading * ahead_m + (0.0, probe_cap_m, 0.0)
            hit = ground.distance_down_m(start)
            seen = (
                -probe_cap_m if hit < 0 else np.clip(probe_cap_m - hit, -probe_cap_m, probe_cap_m)
            )
            assert observation[index] == pytest.approx(seen, abs=tolerance_m), ahead_m

    ground_under_m = np.array(ground_under_m)
    assert np.isclose(ground_under_m, 1.2, atol=0.01).any(), "never over a box"
    assert ((ground_under_m > 0.1) & (ground_under_m < 1.1)).any(), "never over the ramp"
    assert np.isclose(ground_under_m, 0.0, atol=0.01).any(), "never over the floor"


def test_a_course_of_an_eval_is_in_the_mujoco_world_of_its_car():
    config = load_sim_config(stage="F", widened=False)
    highest = {}
    for name, pieces in (("ramp", [RAMP_AND_BOXES[1]]), ("flat", [])):
        flights = MujocoEval("off", config, 2, 0, course_json=course_json(pieces))
        cars = MujocoCars(2, config, threads=2)
        cars.place(flights)
        highest[name] = 0.0
        while flights.stepping():
            commands, active = flights.begin_physics_step()
            cars.batch.step(commands, active, cars.rows)
            flights.finish_physics_step(cars.rows)
            heights = field(cars.rows, mujoco_row_fields(), "position_m")[:, 1]
            highest[name] = max(highest[name], float(heights.max()))

    # The ramp's lip is over 2 m up; without it the car stays near its rest height.
    assert highest["ramp"] > 2.0 > 1.0 > highest["flat"]


def test_every_stage_f_episode_gets_the_plates_push_once():
    seeds = 24
    config = load_sim_config(stage="F")
    flights = MujocoEval("off", config, seeds, 1_500_000)
    cars = MujocoCars(seeds, config, threads=4)
    cars.place(flights)
    layout, command_layout = mujoco_row_fields(), mujoco_command_fields()
    pushes = np.zeros(seeds, int)
    previous = None

    while flights.stepping():
        commands, active = flights.begin_physics_step()
        impulses = field(commands, command_layout, "push_n_s")
        turns = field(commands, command_layout, "angular_push_n_m_s")
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
        for car in np.flatnonzero(np.abs(impulses).sum(axis=1)):
            pushes[car] += 1
            assert impulses[car][1] > 10_000.0, "a strong plate throws the car up"
            assert np.abs(turns[car]).max() > 4_000.0
            # What the push changed, seen in the velocity the step started from.
            before = field(cars.rows, layout, "linear_velocity_before_step_m_s")[car]
            change = before - field(previous, layout, "linear_velocity_m_s")[car]
            np.testing.assert_allclose(change, impulses[car] / CAR_MASS_KG, atol=1e-3)
        previous = cars.rows.copy()

    np.testing.assert_array_equal(pushes, 1)


def test_a_stage_f_car_rolls_in_without_skidding():
    config = load_sim_config(stage="F", widened=False)
    flights = MujocoEval("off", config, 4, 0)
    _, placements, *_ = flights.placements()

    speed_m_s = placements[:, 7]
    assert (speed_m_s >= 10.0).all()
    # Wheel radius 0.34 m (vehicle.toml).
    np.testing.assert_allclose(placements[:, 14], speed_m_s / 0.34, rtol=1e-5)
    drops = MujocoEval("off", load_sim_config(), 4, 0).placements()[1]
    np.testing.assert_array_equal(drops[:, 14], 0.0)


def test_a_stage_f_eval_gives_the_same_report_on_1_and_8_threads():
    config = load_sim_config(stage="F")

    one, eight = (run_mujoco_eval("pd", config, 32, 1_500_000, threads=n) for n in (1, 8))

    assert one == eight
    assert len({row["preset"] for row in json.loads(one)["episodes"]}) > 2


@pytest.mark.parametrize(
    ("piece", "kind"),
    [
        (
            {"type": "kicker", "pos": [20, 0, 0], "length": 10, "width": 4, "angle_deg": 8,
             "side": "left"},
            "kicker",
        ),
        ({"type": "gap", "pos": [20, 0, 0], "length": 8, "pit_depth": 0, "entry_height": 0},
         "gap in the floor"),
    ],
)  # fmt: skip
def test_a_piece_mujoco_cannot_take_is_refused_by_name(piece, kind):
    config = load_sim_config(stage="F")
    flights = MujocoEval("off", config, 1, 0, course_json=course_json([piece]))

    with pytest.raises(ValueError, match=rf"piece 0 \({kind}\) is not supported"):
        flights.placements()


def test_a_course_that_cannot_be_read_is_refused():
    with pytest.raises(ValueError, match="course_json"):
        MujocoEval("off", load_sim_config(), 1, 0, course_json="{}")


def test_runs_on_a_course_with_solids_are_not_recorded(tmp_path):
    config = load_sim_config(stage="F", widened=False)
    flights = MujocoEval("off", config, 1, 0, course_json=course_json(RAMP_AND_BOXES))
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    request = RecordRequest(parse_choice("all"), tmp_path, None)

    with pytest.raises(ValueError, match="cannot be recorded"):
        cars.module.Recorder(cars.batch, request.directory, [(0, 0)])


def test_the_course_speed_report_times_every_stage_and_reset(tmp_path):
    from ninelives.measure_course_speed import main

    out = tmp_path / "speed.json"
    main(
        ["--before", os.environ["PYTHONPATH"], "--cars", "2", "--repeats", "1", "--seconds",
         "0.05", "--threads", "2", "--resets", "1", "--out", str(out)]
    )  # fmt: skip

    report = json.loads(out.read_text())
    assert list(report["speed"]) == ["stage_a_before", "stage_a_after", "stage_f_after"]
    assert all(results[0]["steps_per_second"] > 0 for results in report["speed"].values())
    reset = report["reset"]
    for case in ("flat_ground", "stage_f", "ramp_and_box"):
        assert 0 < reset[case]["place_ms_per_car"] < reset[case]["reset_ms_per_car"]
    # A car on a course compiles its own model.
    assert reset["ramp_and_box"]["place_ms_per_car"] > 3 * reset["stage_f"]["place_ms_per_car"]


def test_an_earlier_build_that_cannot_be_measured_says_why(tmp_path):
    from ninelives.measure_course_speed import measure_before

    with pytest.raises(RuntimeError, match="ninelives"):
        measure_before(str(tmp_path), 1, 1, 0.05)

"""Courses, Stage D and Stage F in the MuJoCo batch: the ground the controller sees is the
ground MuJoCo collides with, the car drives over each piece Stage D draws, walls and slopes
are judged along their own surfaces, a plate pushes the car once, and what the batch cannot
take is refused. Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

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

from ninelives.mujoco_batch import MujocoBatchedSim, MujocoCars, run_mujoco_eval  # noqa: E402

# The car starts on a parked car's roof, drives off it, up the ramp and over a second row.
RAMP_AND_BOXES = [
    {"type": "car_row", "pos": [-2.25, 0, 0], "count": 1, "height": 1.2},
    {"type": "ramp", "pos": [20, 0, 0], "length": 12, "width": 10, "angle_deg": 18},
    {"type": "car_row", "pos": [45, 0, 0], "count": 2, "height": 1.2},
]
# One of each piece Stage D draws in MuJoCo (the others are left out, ADR-004), at sizes
# from configs/pieces.json.
KICKER = {
    "type": "kicker", "pos": [30, 0, 0], "length": 14, "width": 4, "angle_deg": 8,
    "side": "left",
}  # fmt: skip
# It starts behind the car, so a car can steer into its wall without meeting the wall's end.
HALFPIPE = {"type": "halfpipe", "pos": [-10, 0, 0], "radius": 5, "length": 60}
KICK_PLATE = {
    "type": "kick_plate", "pos": [30, 0, 0], "impulse": [0, 3000, 2000],
    "angular": [1500, 0, 0],
}  # fmt: skip
# The front_flip preset at strength 1.
FLIP_PLATE = {
    "type": "kick_plate", "pos": [30, 0, 0], "impulse": [0, 9000, 0],
    "angular": [0, 0, -9000],
}  # fmt: skip
FINISH = {"type": "finish", "pos": [80, 0, 0]}
# The flip plate's presets and the plain car (configs/pieces.json, vehicle.toml).
CAR_MASS_KG = 1800.0


def course_json(pieces: list[dict], start_height_m: float = 0.7, start_yaw_deg: float = 0) -> str:
    return json.dumps(
        {
            "version": 1,
            "name": "test",
            "start": {"pos": [0, start_height_m, 0], "yaw": start_yaw_deg},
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


def drive(stage: str, course: str) -> tuple[list, list]:
    """One car driven by the bot (thrusters off) on `course`: after each physics step its
    row and observation, and MuJoCo's height of the ground under it. The controller's
    height and terrain probes must match MuJoCo's rays on every step."""
    # Height and terrain probes come from the Rust copy of the course. Both copies are
    # built from the same corners, so they differ by single-precision rounding over tens of
    # metres and by the digits MJCF text keeps: well inside 1 mm.
    tolerance_m = 1e-3
    names = [spec["name"] for spec in obs_spec()]
    height_at = names.index("height")
    probes = {
        float(name.split(".")[1][:-1]): names.index(name) for name in names if "probe" in name
    }
    height_cap_m = obs_spec()[height_at]["high"]
    probe_cap_m = obs_spec()[probes[2.0]]["high"]
    config = load_sim_config(stage=stage, widened=False)
    flights = MujocoEval("off", config, 1, 0, course_json=course)
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    ground = MujocoGround(cars, 0)
    layout = mujoco_row_fields()
    rows = []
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
        rows.append(cars.rows.copy())
        ground_under_m.append(position[1] - down)
        for ahead_m, index in probes.items():
            start = position + heading * ahead_m + (0.0, probe_cap_m, 0.0)
            hit = ground.distance_down_m(start)
            seen = (
                -probe_cap_m if hit < 0 else np.clip(probe_cap_m - hit, -probe_cap_m, probe_cap_m)
            )
            assert observation[index] == pytest.approx(seen, abs=tolerance_m), ahead_m
    return rows, ground_under_m


def test_the_ground_the_controller_sees_is_the_ground_mujoco_has():
    _, ground_under_m = drive("F", course_json(RAMP_AND_BOXES, 1.9))

    ground_under_m = np.array(ground_under_m)
    assert np.isclose(ground_under_m, 1.2, atol=0.01).any(), "never over a box"
    assert ((ground_under_m > 0.1) & (ground_under_m < 1.1)).any(), "never over the ramp"
    assert np.isclose(ground_under_m, 0.0, atol=0.01).any(), "never over the floor"


@pytest.mark.parametrize(
    ("piece", "start_yaw_deg", "finish_x_m", "over_x_m", "rises_m"),
    [
        # The kicker is on the left of the centre line, so the car takes it with one side.
        (KICKER, 4, 80, (30, 44), 0.25),
        # Heading a little right, the car runs up the halfpipe's curved wall.
        (HALFPIPE, -6, 40, (20, 40), 0.25),
    ],
    ids=["kicker", "halfpipe"],
)
def test_the_car_drives_over_each_solid_piece_stage_d_draws(
    piece, start_yaw_deg, finish_x_m, over_x_m, rises_m
):
    finish = {"type": "finish", "pos": [finish_x_m, 0, 0]}
    course = course_json([piece, finish], start_yaw_deg=start_yaw_deg)

    rows, ground_under_m = drive("D", course)

    layout = mujoco_row_fields()
    position = np.array([field(row, layout, "position_m")[0] for row in rows])
    wheels = np.array([field(row, layout, "wheel_contact")[0] for row in rows])
    over = (position[:, 0] > over_x_m[0]) & (position[:, 0] < over_x_m[1])
    assert wheels[over].any(axis=1).mean() > 0.5, "the wheels were not on the piece"
    assert max(np.array(ground_under_m)[over]) > rises_m, "never over the piece's surface"
    # The car rests with its centre 0.59 m up (ADR-004).
    assert position[over, 1].max() > 0.59 + rises_m / 2
    assert position[-1, 0] >= finish_x_m - 1, "the finish was not reached"


@pytest.mark.parametrize("plate", [KICK_PLATE, FLIP_PLATE], ids=["kick_plate", "flip_plate"])
def test_each_plate_piece_pushes_the_car_once_by_its_impulse(plate):
    config = load_sim_config(stage="D")
    flights = MujocoEval("off", config, 1, 0, course_json=course_json([plate, FINISH]))
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    pushes = []

    while flights.stepping():
        commands, active = flights.begin_physics_step()
        push = field(commands, mujoco_command_fields(), "push_n_s")[0]
        turn = field(commands, mujoco_command_fields(), "angular_push_n_m_s")[0]
        if push.any() or turn.any():
            pushes.append([*push, *turn])
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)

    assert pushes == [[*plate["impulse"], *plate["angular"]]]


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


def throw(course: str, position_m, rotation_xyzw, velocity_m_s) -> list[str]:
    """Puts an eval's car in the air at a pose and speed, and returns the crash causes of
    the physics step on which its body first touches something."""
    config = load_sim_config(stage="D")
    flights = MujocoEval("off", config, 1, 0, course_json=course)
    cars = MujocoCars(1, config, threads=1)
    mask, placements, drawn, drawn_cars, courses = flights.placements()
    placements[0, :13] = [*position_m, *rotation_xyzw, *velocity_m_s, 0.0, 0.0, 0.0]
    cars.batch.place(mask, placements, drawn, drawn_cars, courses)
    for _ in range(60):
        commands, active = flights.begin_physics_step()
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
        _, events = flights.control_records(active)
        if field(cars.rows, mujoco_row_fields(), "contact_count")[0, 0] > 0:
            decoded = [json.loads(event) for _, event in events]
            return [
                event["Crash"]["cause"]
                for event in decoded
                if isinstance(event, dict) and "Crash" in event
            ]
    raise AssertionError("the body touched nothing")


@pytest.mark.parametrize(
    ("degrees_off_normal", "speed_m_s", "crashes"),
    [
        # The limit is 6 m/s along the surface's normal (vehicle.toml), here +X.
        (0, 5.5, False),
        (0, 8.0, True),
        # At 60 degrees off the normal only half of the speed goes into the wall.
        (60, 8.0, False),
        (60, 11.0, False),
        (60, 13.0, True),
    ],
)
def test_a_wall_hit_is_judged_by_the_speed_into_the_wall(degrees_off_normal, speed_m_s, crashes):
    wall = {"type": "wall", "pos": [30, 0, 0], "height": 4, "with_ramp": False}
    angle = np.radians(degrees_off_normal)
    velocity = (speed_m_s * np.cos(angle), 0.0, speed_m_s * np.sin(angle))
    # The nose (2.1 m ahead of the centre) 5 cm short of the face at x = 30.
    causes = throw(course_json([wall]), (27.85, 2.0, 0.0), (0, 0, 0, 1), velocity)

    assert causes == (["hard_impact"] if crashes else [])


@pytest.mark.parametrize(("into_slope_m_s", "crashes"), [(5.5, False), (6.5, True)])
def test_a_slope_hit_is_judged_along_the_slopes_own_normal(into_slope_m_s, crashes):
    # A 40 degree lip: the ramp's last segment has that slope, so a car falling on it at
    # v m/s closes on it at v cos 40. Read as flat ground, both falls would crash.
    ramp = {"type": "ramp", "pos": [20, 0, 0], "length": 40, "width": 10, "angle_deg": 40}
    speed_m_s = into_slope_m_s / np.cos(np.radians(40))
    course = course_json([ramp])
    config = load_sim_config(stage="D")
    flights = MujocoEval("off", config, 1, 0, course_json=course)
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    ground = MujocoGround(cars, 0)
    # On its side (rolled 90 degrees), the body's side edge 2.1 m ahead of its centre and
    # 1 m below it meets the slope before any tyre does.
    edge_x_m = 59.5
    surface_m = 40.0 - ground.distance_down_m(np.array([edge_x_m, 40.0, 0.0]))
    rolled = (np.sin(np.pi / 4), 0.0, 0.0, np.cos(np.pi / 4))
    start = (edge_x_m - 2.1, surface_m + 1.0 + 0.05, 0.0)

    causes = throw(course, start, rolled, (0.0, -speed_m_s, 0.0))

    assert causes == (["hard_impact"] if crashes else [])


def test_the_car_drives_over_a_walls_ramp():
    wall = {"type": "wall", "pos": [30, 0, 0], "height": 1, "with_ramp": True}
    finish = {"type": "finish", "pos": [100, 0, 0]}

    rows, ground_under_m = drive("D", course_json([wall, finish]))

    # The curve's straight segments end a 1 m wall's deck at 1.147 m (course_build.rs).
    assert max(ground_under_m) == pytest.approx(1.147, abs=0.01), "never over the deck"
    assert field(rows[-1], mujoco_row_fields(), "position_m")[0, 0] >= 100


def test_a_stage_d_eval_gives_the_same_report_on_1_and_8_threads():
    config = load_sim_config(stage="D")

    one, eight = (run_mujoco_eval("pd", config, 32, 1_500_000, threads=n) for n in (1, 8))

    assert one == eight
    assert json.loads(one)["summary"]["success_rate"] > 0.5


def test_stage_d_training_is_the_same_on_1_and_8_threads():
    config = load_sim_config(stage="D")
    runs = []
    for threads in (1, 8):
        sim = MujocoBatchedSim(8, config, seed=3, threads=threads)
        steps = [sim.reset()]
        rng = np.random.default_rng(0)
        for _ in range(300):
            steps.extend(sim.step(rng.uniform(-1, 1, (8, 10)).astype(np.float32))[:4])
        runs.append(steps)

    for one, eight in zip(*runs, strict=True):
        np.testing.assert_array_equal(one, eight)


def test_a_seed_gives_the_same_stage_d_course_every_time():
    config = load_sim_config(stage="D")

    first, again, other = (
        MujocoEval("off", config, 8, seed).placements()[4] for seed in (7, 7, 8)
    )

    assert first == again
    assert first != other
    assert any(hulls for _, _, hulls in first), "no course had a solid piece"


def test_stage_d_draws_only_the_pieces_whose_hits_can_be_trusted():
    config = json.loads(load_sim_config(stage="D"))
    pieces = json.loads(config["pieces_json"])
    for piece in pieces["pieces"]:
        piece["weight"] = 1.0 if piece["kind"] in ("ramp", "bumps") else 0.0
    config["pieces_json"] = json.dumps(pieces)

    with pytest.raises(ValueError, match="at least one piece needs a weight above zero"):
        MujocoEval("off", json.dumps(config), 1, 0)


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
            {"type": "corkscrew", "pos": [20, 0, 0], "length": 15, "width": 4, "angle_deg": 8,
             "bank_deg": 8, "side": "left"},
            "corkscrew",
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
    paths = ["stage_a_before", "stage_a_after", "stage_d_after", "stage_f_after"]
    assert list(report["speed"]) == paths
    assert all(results[0]["steps_per_second"] > 0 for results in report["speed"].values())
    before, after = report["reset"]["before"], report["reset"]["after"]
    assert list(before) == ["flat_ground", "stage_f", "ramp_and_box"]
    for times in [*before.values(), *after.values()]:
        assert 0 < times["place_ms_per_car"] < times["reset_ms_per_car"]
    # A car on a course compiles its own model.
    for on_a_course in ("ramp_and_box", "stage_d"):
        assert after[on_a_course]["place_ms_per_car"] > 3 * after["stage_f"]["place_ms_per_car"]


def test_an_earlier_build_that_cannot_be_measured_says_why(tmp_path):
    from ninelives.measure_course_speed import on_earlier_build

    with pytest.raises(RuntimeError, match="ninelives"):
        on_earlier_build(str(tmp_path), "ninelives.measure_mujoco_batch.measure_once")

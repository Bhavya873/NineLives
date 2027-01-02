"""Outside forces (scenarios.toml `[outside_forces]`): wind and shoves on MuJoCo cars.
Most tests need the C++ build."""

import hashlib
import json
import platform
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

from ninelives import eval, physics_fingerprint
from ninelives.sim_config import (
    DEFAULT_CAR,
    OutsideForces,
    SimInputs,
    load_sim_config,
    scenarios_text,
)
from ninelives.toml_edit import set_toml_value
from ninelives_sim import (
    BatchedSim,
    MujocoEval,
    driving_air_kg,
    fly_play_moments,
    mujoco_row_fields,
    obs_spec,
)

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mcap_protobuf")

from ninelives.mujoco_batch import MujocoBatchedSim, MujocoCars, run_mujoco_eval  # noqa: E402
from ninelives.recording import RecordRequest  # noqa: E402
from ninelives.replay_recording import read_run, replay  # noqa: E402

# Made by the code before outside forces existed, with the recipe of `result_hashes`.
BEFORE = json.loads((Path(__file__).parent / "data" / "outside_forces_before.json").read_text())
STAGES = "ABCDEF"
# Strength for the tests that find the shoves in the commands: they are too small to
# change a flight much, and no other push is this small.
TINY_STRENGTH = 0.01
TINY_IMPULSE_N_S, TINY_ANGULAR_N_M_S = 80.01, 30.01
# A contact this close counts as touching (nl_rules::contacts).
TOUCH_DISTANCE_M = 0.005
CONTACT_WIDTH = 9
CAR_MASS_KG = 1800.0
STEPS_PER_S = 120


def row_slices() -> dict[str, slice]:
    ends = np.cumsum([width for _, width in mujoco_row_fields()])
    return {
        name: slice(end - width, end)
        for (name, width), end in zip(mujoco_row_fields(), ends, strict=True)
    }


ROW = row_slices()


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def eval_hash(controller: str, stage: str, dr: bool, car: str = DEFAULT_CAR) -> str:
    report = eval.evaluate(
        controller, stage, "realistic", 3, 5_000, randomize=dr, simulator="mujoco", car=car
    )
    # The saved results are older than body_touched and settle_after_landing_s.
    rows = [
        {
            name: value
            for name, value in row.items()
            if name not in ("body_touched", "settle_after_landing_s")
        }
        for row in report["episodes"]
    ]
    return digest(rows)


def training_hash(config_json: str, threads: int, steps: int = 600) -> str:
    """Everything a training batch of 6 cars returns under fixed random actions."""
    sim = MujocoBatchedSim(6, config_json, 11, threads)
    sim.set_stage_mix([(stage, 1.0, 0) for stage in STAGES])
    seen = hashlib.sha256(sim.reset().tobytes())
    actions = np.random.default_rng(3)
    for _ in range(steps):
        results = sim.step(actions.uniform(-1, 1, (6, 10)).astype(np.float32))
        for array in results[:4]:
            seen.update(np.ascontiguousarray(array).tobytes())
    return seen.hexdigest()


def result_hashes() -> dict[str, str]:
    cases = {}
    for controller in ("pd", "hybrid"):
        for stage in STAGES:
            for dr in (False, True):
                name = f"{controller} {stage}{' dr' if dr else ''}"
                cases[name] = eval_hash(controller, stage, dr)
    for stage in STAGES:
        cases[f"pd {stage} reported"] = eval_hash("pd", stage, False, "reported")
    cases["training"] = training_hash(load_sim_config(randomize=True), 4)
    return cases


def test_strength_0_gives_bit_for_bit_the_results_from_before_outside_forces():
    here = f"{platform.system()}-{platform.machine()}"
    if here != BEFORE["platform"]:
        pytest.skip(f"the earlier results were made on {BEFORE['platform']}, not {here}")
    assert OutsideForces.of(scenarios_text(True)).strength == 0

    assert result_hashes() == BEFORE["cases"]


def without_the_table(config_json: str) -> str:
    config = json.loads(config_json)
    head, separator, _ = config["scenarios_toml"].partition("[outside_forces]")
    assert separator
    return json.dumps({**config, "scenarios_toml": head})


def test_strength_0_is_the_same_as_no_outside_forces_table():
    config = load_sim_config(randomize=True, outside_forces=OutsideForces(0.0, False, False))

    assert training_hash(config, 2, 200) == training_hash(without_the_table(config), 2, 200)


def test_one_seed_gives_the_same_result_on_1_and_8_threads():
    config = load_sim_config(randomize=True, outside_forces=OutsideForces(1.0))
    assert training_hash(config, 1) == training_hash(config, 8)

    for stage in STAGES:
        config = load_sim_config(stage=stage, outside_forces=OutsideForces(1.0))
        one = run_mujoco_eval("pd", config, 8, 40, threads=1)
        assert one == run_mujoco_eval("pd", config, 8, 40, threads=8), stage


def test_the_forces_change_the_flights_but_not_what_the_controller_sees_at_the_start():
    calm, windy = (load_sim_config(outside_forces=OutsideForces(s)) for s in (0.0, 1.0))
    starts = [MujocoBatchedSim(8, config, 5, 2).reset() for config in (calm, windy)]

    np.testing.assert_array_equal(*starts)
    assert starts[0].shape[1] == len(obs_spec())
    assert training_hash(calm, 2, 200) != training_hash(windy, 2, 200)


def steady_calm(cars: int) -> np.ndarray:
    """A wind row of still air for each car."""
    return np.tile(np.array([0.0, 0.0, 1.0, 0.0], np.float32), (cars, 1))


def level_placements(cars: int) -> np.ndarray:
    """Cars at rest, level, 80 m up, nose along +X, with a full tank."""
    pose = [0.0, 80.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 260.0, 0.0]
    return np.tile(np.array(pose, np.float32), (cars, 1))


def fly_batch(winds: np.ndarray, pushes: np.ndarray, steps: int) -> np.ndarray:
    """Each car's last row after `steps` with no throttle, given its wind row and its push
    (impulse then angular impulse, world frame) on the first step."""
    count = len(winds)
    cars = MujocoCars(count, load_sim_config(), threads=2)
    mask = np.ones(count, bool)
    cars.batch.place(
        mask, level_placements(count), winds=winds, wind_seeds=np.arange(count, dtype=np.uint64)
    )
    for step in range(steps):
        commands = np.zeros((count, 18), np.float32)
        if step == 0:
            commands[:, 12:18] = pushes
        cars.batch.step(commands, mask, cars.rows)
    return cars.rows.copy()


def test_a_push_off_the_centre_changes_speed_and_spin_as_worked_by_hand():
    # The push `outside_forces_tests.rs` gets for 1,000 N·s towards the car's right
    # (+Z) at 2.1 m ahead of the centre of mass: -2,100 N·m·s about +Y.
    pushes = np.zeros((2, 6), np.float32)
    pushes[1] = (0.0, 0.0, 1000.0, 0.0, -2100.0, 0.0)

    rows = fly_batch(steady_calm(2), pushes, 1)

    speed = rows[1][ROW["linear_velocity_m_s"]] - rows[0][ROW["linear_velocity_m_s"]]
    spin = rows[1][ROW["angular_velocity_rad_s"]] - rows[0][ROW["angular_velocity_rad_s"]]
    # 1,000 N·s / 1,800 kg, and 2,100 N·m·s / 3,250 kg·m² of yaw inertia.
    np.testing.assert_allclose(speed, [0.0, 0.0, 0.5556], atol=2e-3)
    np.testing.assert_allclose(spin, [0.0, -0.646, 0.0], atol=2e-3)


def side_wind_config(strength: float) -> str:
    """A steady wind of 30 m/s at strength 1, without gusts and shoves."""
    config = json.loads(load_sim_config(outside_forces=OutsideForces(strength, shoves=False)))
    text = config["scenarios_toml"]
    text = set_toml_value(text, "wind.storm.mean_speed_m_s", 30.0)
    config["scenarios_toml"] = set_toml_value(text, "wind.storm.gust_std_m_s", 0.0)
    return json.dumps(config)


def fly_level(config: str, yaw_rad: float, steps: int) -> np.ndarray:
    """The last row of the eval car of seed 3, level and at rest 80 m up with its nose at
    `yaw_rad`, after `steps` with no throttle."""
    start = [0.0, 80.0, 0.0, 0.0, np.sin(yaw_rad / 2), 0.0, np.cos(yaw_rad / 2)]
    starts = np.array([start + [0.0] * 6], np.float32)
    flights = MujocoEval("off", config, 1, 3, starts=starts)
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    for _ in range(steps):
        commands, active = flights.begin_physics_step()
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
    return cars.rows[0].copy()


def test_a_steady_side_wind_changes_speed_and_spin_as_worked_by_hand():
    # Half of 30 m/s is 15 m/s. On the side's 5.5 m² of drag area that is
    # 0.5 x 1.2 x 5.5 x 15² = 742.5 N, 0.3 m behind and 0.1 m above the centre of mass.
    windy_config = side_wind_config(0.5)
    flights = MujocoEval("off", windy_config, 1, 3)
    mean_m_s, gust_m_s, _, yaw_rad = flights.placements()[5][0]
    assert (mean_m_s, gust_m_s) == (15.0, 0.0)
    # The nose a quarter turn left of the wind: it then blows towards the car's right.
    nose_rad = float(yaw_rad) + np.pi / 2
    seconds = 0.1

    windy, calm = (
        fly_level(config, nose_rad, round(seconds * STEPS_PER_S))
        for config in (windy_config, side_wind_config(0.0))
    )

    front = np.array([np.cos(nose_rad), 0.0, -np.sin(nose_rad)])
    right = np.array([np.sin(nose_rad), 0.0, np.cos(nose_rad)])
    speed = windy[ROW["linear_velocity_m_s"]] - calm[ROW["linear_velocity_m_s"]]
    # Across the ground only: in the wind the car's fall also meets more drag.
    np.testing.assert_allclose(
        speed[[0, 2]], (right * (742.5 / CAR_MASS_KG) * seconds)[[0, 2]], atol=2e-4
    )
    spin = windy[ROW["angular_velocity_rad_s"]] - calm[ROW["angular_velocity_rad_s"]]
    roll_rad_s = 0.1 * 742.5 / 850.0 * seconds
    yaw_rate_rad_s = 0.3 * 742.5 / 3250.0 * seconds
    expected = front * roll_rad_s + np.array([0.0, yaw_rate_rad_s, 0.0])
    np.testing.assert_allclose(spin, expected, atol=4e-4)


def test_one_cars_wind_and_push_do_not_reach_the_others():
    calm = steady_calm(4)
    pushes = np.zeros((4, 6), np.float32)
    winds, shoved = calm.copy(), pushes.copy()
    winds[1] = (15.0, 5.0, 1.5, 0.7)
    shoved[2] = (4000.0, 0.0, 0.0, 0.0, 1500.0, 0.0)

    plain = fly_batch(calm, pushes, 60)
    forced = fly_batch(winds, shoved, 60)

    np.testing.assert_array_equal(forced[[0, 3]], plain[[0, 3]])
    for car in (1, 2):
        assert not np.array_equal(forced[car], plain[car])


@dataclass
class Flown:
    """Every physics step of a batch of eval cars."""

    commands: np.ndarray
    rows: np.ndarray
    active: np.ndarray
    placements: np.ndarray
    episodes: list[dict]

    def shoves(self) -> np.ndarray:
        """(step, car) of every shove of a run at `TINY_STRENGTH`."""
        impulse = np.linalg.norm(self.commands[:, :, 12:15], axis=2)
        angular = np.linalg.norm(self.commands[:, :, 15:18], axis=2)
        small = (impulse <= TINY_IMPULSE_N_S) & (angular <= TINY_ANGULAR_N_M_S)
        return np.argwhere(small & ((impulse > 0) | (angular > 0)))

    def rotation_before(self, step: int, car: int) -> np.ndarray:
        if step == 0:
            return self.placements[car, 3:7]
        return self.rows[step - 1, car][ROW["rotation_xyzw"]]

    def touching(self, step: int, car: int) -> bool:
        row = self.rows[step, car]
        count = int(row[ROW["contact_count"]][0])
        distances = row[ROW["contacts"]][3::CONTACT_WIDTH][:count]
        return bool(row[ROW["wheel_contact"]].any() or (distances <= TOUCH_DISTANCE_M).any())


def fly(stage: str, forces: OutsideForces, cars: int = 100, controller: str = "off") -> Flown:
    config = load_sim_config(stage=stage, outside_forces=forces)
    flights = MujocoEval(controller, config, cars, 7_000)
    batch = MujocoCars(cars, config, threads=8)
    placements = np.array(flights.placements()[1])
    batch.place(flights)
    commands, rows, active = [], [], []
    while flights.stepping():
        command, flying = flights.begin_physics_step()
        batch.batch.step(command, flying, batch.rows)
        flights.finish_physics_step(batch.rows)
        commands.append(np.array(command))
        rows.append(batch.rows.copy())
        active.append(np.array(flying))
    episodes = json.loads(flights.report())["episodes"]
    return Flown(np.array(commands), np.array(rows), np.array(active), placements, episodes)


@pytest.fixture(scope="module")
def shoved() -> dict[str, Flown]:
    return {stage: fly(stage, OutsideForces(TINY_STRENGTH, wind=False)) for stage in STAGES}


def up_alignment(rotation: np.ndarray) -> float:
    x, _, z, _ = rotation
    return float(1 - 2 * (x * x + z * z))


def tilted_shoves_in_the_air(flown: Flown) -> set[int]:
    """The cars shoved while nothing touched them and they were tilted past 60°."""
    cars = set()
    for step, car in flown.shoves():
        in_air = step == 0 or not flown.touching(step - 1, car)
        if in_air and up_alignment(flown.rotation_before(step, car)) < 0.5:
            cars.add(int(car))
    return cars


def first_landing(flown: Flown, car: int) -> int | None:
    """The step of the first contact after more than 0.3 s with nothing touching."""
    flying_since = None
    for step in range(int(flown.active[:, car].sum())):
        if not flown.touching(step, car):
            flying_since = step if flying_since is None else flying_since
        elif flying_since is not None and step - flying_since > 0.3 * STEPS_PER_S:
            return step
        else:
            flying_since = None
    return None


def share_shoved_just_before_landing(flown: Flown) -> float:
    shoves = {(int(step), int(car)) for step, car in flown.shoves()}
    landed = hit = 0
    for car in range(flown.rows.shape[1]):
        landing = first_landing(flown, car)
        if landing is None:
            continue
        landed += 1
        window = range(landing - round(0.25 * STEPS_PER_S), landing + 1)
        hit += any((step, car) in shoves for step in window)
    assert landed > 50
    return hit / landed


def test_shoves_happen_on_every_stage(shoved):
    for stage, flown in shoved.items():
        cars = {int(car) for _, car in flown.shoves()}
        assert len(cars) > 60, stage


def test_some_shoves_come_during_a_flip(shoved):
    # Stage F's plate flips the car; many Stage A drops tumble.
    assert len(tilted_shoves_in_the_air(shoved["F"])) > 80
    assert len(tilted_shoves_in_the_air(shoved["A"])) > 30


@pytest.mark.parametrize("stage", ["A", "C", "F"])
def test_some_shoves_come_just_before_touchdown(shoved, stage):
    # A timed shove alone would fall in that quarter second for under one car in ten.
    assert share_shoved_just_before_landing(shoved[stage]) > 0.3


def test_every_shove_pushes_along_a_line_through_the_body(shoved):
    half_m = tomllib.loads(SimInputs.read().vehicle_toml)["chassis"]["half_extents_m"]
    for flown in shoved.values():
        for step, car in flown.shoves():
            x, y, z, w = flown.rotation_before(step, car)
            to_body = np.array(
                [
                    [1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)],
                    [2 * (x * y - z * w), 1 - 2 * (x * x + z * z), 2 * (y * z + x * w)],
                    [2 * (x * z + y * w), 2 * (y * z - x * w), 1 - 2 * (x * x + y * y)],
                ]
            )
            impulse = to_body @ flown.commands[step, car, 12:15]
            angular = to_body @ flown.commands[step, car, 15:18]
            assert crosses_box(impulse, angular, np.array(half_m) + 0.01), (step, car)


def crosses_box(impulse: np.ndarray, angular: np.ndarray, half_m: np.ndarray) -> bool:
    """True if a force along `impulse` with moment `angular` about the origin acts on a
    line through the box of half size `half_m`."""
    foot = np.cross(impulse, angular) / impulse.dot(impulse)
    direction = impulse / np.linalg.norm(impulse)
    enter, leave = -np.inf, np.inf
    for start, along, half in zip(foot, direction, half_m, strict=True):
        if abs(along) < 1e-9:
            if abs(start) > half:
                return False
            continue
        near, far = sorted(((-half - start) / along, (half - start) / along))
        enter, leave = max(enter, near), min(leave, far)
    return enter <= leave


def test_a_shove_in_the_air_changes_the_cars_speed_by_impulse_over_mass():
    flown = fly("A", OutsideForces(1.0, wind=False), cars=50)
    pushed = np.argwhere((flown.commands[:, :, 12:15] != 0).any(axis=2))
    checked = 0
    for step, car in pushed:
        if step == 0 or flown.touching(step - 1, car) or flown.touching(step, car):
            continue
        before, after = (flown.rows[s, car][ROW["linear_velocity_m_s"]] for s in (step - 1, step))
        impulse = flown.commands[step, car, 12:15]
        # Across the ground only drag is left, which is under 0.02 m/s in one step.
        np.testing.assert_allclose(
            (after - before)[[0, 2]], impulse[[0, 2]] / CAR_MASS_KG, atol=0.03
        )
        checked += 1
    assert checked > 30


def test_stage_e_keeps_its_knocks_and_the_shoves_come_on_top(shoved):
    flown = shoved["E"]
    impulse = np.linalg.norm(flown.commands[:, :, 12:15], axis=2)
    knocked = {int(car) for _, car in np.argwhere(impulse > TINY_IMPULSE_N_S)}

    assert len(knocked) > 50
    assert len(knocked & {int(car) for _, car in flown.shoves()}) > 40


def test_success_waits_for_a_full_hold_after_the_last_shove():
    hold_s = tomllib.loads(scenarios_text(True))["episode"]["success_hold_s"]
    flown = fly("A", OutsideForces(TINY_STRENGTH, wind=False), controller="pd")
    last_shove = {int(car): int(step) for step, car in flown.shoves()}
    waited = [
        row["duration_s"] - last_shove[car] / STEPS_PER_S
        for car, row in enumerate(flown.episodes)
        if row["success"] and car in last_shove
    ]

    assert len(waited) > 20
    assert min(waited) >= hold_s - 1 / STEPS_PER_S


def test_a_stage_f_run_at_half_strength_flies_again_step_for_step(tmp_path):
    forces = OutsideForces(0.5)
    record = RecordRequest((12,), tmp_path)

    eval.evaluate("pd", "F", "realistic", 1, 12, simulator="mujoco", record=record,
                  outside_forces=forces)  # fmt: skip

    path = tmp_path / "seed_12.mcap"
    held = json.loads(read_run(path).metadata["outside_forces"])
    assert held == {"strength": 0.5, "wind": True, "shoves": True}
    assert replay(path) is None
    calm = eval.evaluate("pd", "F", "realistic", 1, 12, simulator="mujoco")
    assert json.loads(read_run(path).metadata["result"]) != calm["episodes"][0]


def test_the_reported_car_draws_its_tank_as_the_same_share_of_its_own_size():
    tanks = {}
    for car in ("current", "reported"):
        flights = MujocoEval("pd", load_sim_config(randomize=True, car=car), 30, 0)
        drawn = [json.loads(text) for text in flights.drawn_values_jsons()]
        tanks[car] = np.array([values["tank_capacity_kg"] for values in drawn])

    np.testing.assert_allclose(tanks["reported"], tanks["current"] * 250.0 / 260.0, rtol=1e-6)
    assert tanks["reported"].std() > 10


def test_the_reported_cars_random_run_flies_again_step_for_step(tmp_path):
    record = RecordRequest((4,), tmp_path)

    report = eval.evaluate(
        "pd", "A", "realistic", 1, 4, randomize=True, simulator="mujoco", car="reported",
        record=record, outside_forces=OutsideForces(0.5),
    )  # fmt: skip

    path = tmp_path / "seed_4.mcap"
    metadata = read_run(path).metadata
    assert report["randomized"] and metadata["car"] == "reported"
    assert json.loads(metadata["drawn"])["mass_kg"] != 1700.0
    assert replay(path) is None


@pytest.mark.parametrize("strength", [-0.1, 1.5, float("nan"), float("inf")])
def test_a_strength_outside_0_to_1_is_refused(strength):
    with pytest.raises(ValueError, match="strength must be from 0 to 1"):
        OutsideForces(strength)


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ('strength = "0.5"', "strength must be from 0 to 1"),
        ("strength = true", "strength must be from 0 to 1"),
        ('wind = "no"', "wind must be true or false"),
    ],
)
def test_a_wrongly_typed_value_in_the_config_text_is_refused(line, problem):
    with pytest.raises(ValueError, match=problem):
        OutsideForces.of(f"[outside_forces]\n{line}\n")


def test_the_simulator_refuses_a_bad_value_in_the_config_text():
    config = json.loads(load_sim_config())
    text = set_toml_value(config["scenarios_toml"], "outside_forces.strength", 2.0)

    with pytest.raises(ValueError, match="outside_forces.strength` must be from 0 to 1"):
        MujocoEval("pd", json.dumps({**config, "scenarios_toml": text}), 1, 0)


# Each is refused before it reads the moments or the course, so they are left empty.
RAPIER_RUNNERS = {
    "eval": lambda: eval.evaluate("pd", "A", "realistic", 1, 0, outside_forces=OutsideForces(0.5)),
    "batch": lambda: BatchedSim(1, load_sim_config(outside_forces=OutsideForces(0.5)), 0),
    "play moments": lambda: fly_play_moments(
        "pd", load_sim_config(outside_forces=OutsideForces(0.5)), ""
    ),
    "driving": lambda: driving_air_kg(
        "pd", load_sim_config(outside_forces=OutsideForces(0.5)), "", 1.0
    ),
}


@pytest.mark.parametrize("runner", RAPIER_RUNNERS)
def test_rapier_refuses_outside_forces(runner):
    message = (
        "sim config JSON: outside forces work only on MuJoCo "
        '(set outside_forces.strength to 0, or use simulator "mujoco")'
    )

    with pytest.raises(ValueError, match=re.escape(message)):
        RAPIER_RUNNERS[runner]()


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--outside-forces", "2"], "from 0 to 1"),
        (["--no-wind"], "need --outside-forces above 0"),
        (["--no-shoves", "--outside-forces", "0"], "need --outside-forces above 0"),
    ],
)
def test_the_eval_command_refuses_what_it_cannot_fly(tmp_path, capsys, options, message):
    base = ["--controller", "pd", "--simulator", "mujoco", "--episodes", "1"]

    with pytest.raises(SystemExit):
        eval.main([*base, "--out", str(tmp_path), *options])

    assert message in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_the_eval_command_names_the_setting_in_the_report_and_its_files(tmp_path):
    base = ["--controller", "pd", "--simulator", "mujoco", "--episodes", "2"]

    eval.main([*base, "--out", str(tmp_path), "--outside-forces", "0.5", "--no-wind"])
    eval.main([*base, "--out", str(tmp_path), "--outside-forces", "0"])

    shoved_report = json.loads(
        (tmp_path / "eval_pd_A_realistic_outside0.5_no_wind.json").read_text()
    )
    assert shoved_report["outside_forces"] == {"strength": 0.5, "wind": False, "shoves": True}
    assert "outside_forces" not in json.loads((tmp_path / "eval_pd_A_realistic.json").read_text())


def test_the_physics_fingerprint_flies_without_outside_forces():
    urdf = SimInputs.read().urdf
    calm, forced = (
        physics_fingerprint.physics_fingerprint(
            load_sim_config(outside_forces=OutsideForces(strength)), urdf, 4
        )
        for strength in (0.0, 1.0)
    )

    assert calm == forced

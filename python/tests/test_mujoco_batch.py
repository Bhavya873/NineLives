"""The MuJoCo batch behind the training interface: cars placed where the rules say,
the same results on 1 and 8 threads, a short PPO run chosen by one setting, and clear
refusals. Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import json
from pathlib import Path

import numpy as np
import pytest
import yaml

from ninelives.env import NineLivesVecEnv, batched_sim
from ninelives.eval import evaluate
from ninelives.sim_config import CONFIGS_DIR, OutsideForces, load_sim_config
from ninelives.train import train
from ninelives.train_config import load_train_config
from ninelives_sim import (
    BatchedSim,
    MujocoEpisodes,
    MujocoEval,
    mujoco_car_fields,
    mujoco_command_fields,
    mujoco_row_fields,
    run_eval,
    text_hash,
)

ninelives_mujoco = pytest.importorskip("ninelives_mujoco")

from ninelives.mujoco_batch import MujocoBatchedSim, MujocoCars  # noqa: E402
from ninelives.physics_fingerprint import car_fingerprint  # noqa: E402

CARS = 16


def test_both_modules_lay_out_the_rows_the_same_way():
    for theirs, ours in (
        (ninelives_mujoco.ROW_FIELDS, mujoco_row_fields()),
        (ninelives_mujoco.COMMAND_FIELDS, mujoco_command_fields()),
    ):
        assert [tuple(field) for field in theirs] == ours


def no_commands(cars: int) -> np.ndarray:
    return np.zeros((cars, sum(size for _, size in mujoco_command_fields())), np.float32)


def place_at(cars: MujocoCars, rows: list[list[float]]) -> None:
    """Cars at position, rotation, velocity, spin, air and wheel spin."""
    cars.batch.place(np.ones(len(rows), bool), np.array(rows, np.float32))


def test_a_reset_gives_the_same_first_observations_as_rapier():
    seeds = np.arange(CARS, dtype=np.uint64)
    config = load_sim_config()
    rapier = BatchedSim(CARS, config, 0)
    mujoco = batched_sim("mujoco", CARS, config, 0, threads=2)

    np.testing.assert_array_equal(mujoco.reset(seeds), rapier.reset(seeds))


def body_frame(rotation_xyzw: np.ndarray, world: np.ndarray) -> np.ndarray:
    """`world` vectors (N x 3) in the frames of the unit quaternions (N x 4)."""
    axis, w = -rotation_xyzw[:, :3], rotation_xyzw[:, 3:4]
    cross = 2.0 * np.cross(axis, world)
    return world + w * cross + np.cross(axis, cross)


def test_the_cars_start_where_the_first_observations_say():
    episodes = MujocoEpisodes(CARS, load_sim_config(), 0, 1)
    episodes.set_stage_and_level("A", episodes.level_count("A") - 1)
    observations = episodes.reset(np.arange(CARS, dtype=np.uint64))

    mask, placements, *_ = episodes.placements()

    assert mask.all()
    rotation = placements[:, 3:7]
    down = np.tile([0.0, -1.0, 0.0], (CARS, 1))
    # Gravity, spin and velocity in the body frame, then the height.
    np.testing.assert_allclose(observations[:, :3], body_frame(rotation, down), atol=1e-5)
    np.testing.assert_allclose(
        observations[:, 3:6], body_frame(rotation, placements[:, 10:13]), atol=1e-4
    )
    np.testing.assert_allclose(
        observations[:, 6:9], body_frame(rotation, placements[:, 7:10]), atol=1e-4
    )
    np.testing.assert_allclose(observations[:, 9], placements[:, 1], atol=1e-4)
    assert np.abs(placements[:, 10:13]).max() > 1.0, "no drop was spinning"


def test_a_placed_car_reads_back_as_its_row():
    cars = MujocoCars(1, load_sim_config(), threads=1)
    position, linear, angular = [1.0, 30.0, -2.0], [3.0, -1.0, 2.0], [0.3, -0.2, 0.5]
    rotation = [0.5, 0.5, 0.5, 0.5]
    place_at(cars, [position + rotation + linear + angular + [100.0, 0.0]])

    cars.batch.step(no_commands(1), np.array([True]), cars.rows)

    row = cars.rows[0]
    # One step moves the car little; it started with the velocities placed.
    np.testing.assert_allclose(row[:3], position, atol=0.05)
    np.testing.assert_allclose(row[3:7], rotation, atol=0.01)
    np.testing.assert_allclose(row[13:19], linear + angular, atol=1e-5)
    assert row[37] == 100.0


def fly(
    threads: int, steps: int = 400, randomize: bool = False, stage: str = "A"
) -> list[np.ndarray]:
    """Every output of `steps` control steps with seeded random actions, resets included."""
    # Only Arcade draws Stage C's car rows.
    mode = "arcade" if stage == "C" else "realistic"
    config = load_sim_config(mode, stage, randomize=randomize)
    sim = batched_sim("mujoco", CARS, config, 7, threads=threads)
    actions = np.random.default_rng(1).uniform(-1.5, 0.5, (steps, CARS, 10)).astype(np.float32)
    outputs = [sim.reset()]
    episodes = 0
    for row in actions:
        observations, rewards, terminated, truncated, info = sim.step(row)
        outputs += [observations, rewards, terminated, truncated]
        outputs += [info["terminal_obs"], info["reward_terms"]]
        episodes += int(info["done"].sum())
    assert episodes > CARS, "no car was reset and flown again"
    return outputs


@pytest.mark.parametrize("randomize", [False, True])
@pytest.mark.parametrize("stage", ["A", "C", "E", "F"])
def test_the_same_seed_gives_the_same_result_on_1_and_8_threads(stage, randomize):
    # Stage C's episodes are long: more steps for some to end and start again.
    steps = 1200 if stage == "C" else 400
    one, eight = (fly(threads, steps, randomize=randomize, stage=stage) for threads in (1, 8))

    for expected, actual in zip(one, eight, strict=True):
        np.testing.assert_array_equal(actual, expected)


def test_an_eval_on_mujoco_names_the_simulator_and_repeats_exactly():
    first = evaluate("pd", "A", "realistic", 12, 0, simulator="mujoco")
    second = evaluate("pd", "A", "realistic", 12, 0, simulator="mujoco")

    assert first == second
    assert first["simulator"] == "mujoco"
    assert [row["seed"] for row in first["episodes"]] == list(range(12))
    assert "simulator" not in evaluate("pd", "A", "realistic", 1, 0)


def test_a_mujoco_report_names_the_scenarios_it_flew_and_its_draw_mode():
    calm = evaluate("pd", "A", "realistic", 1, 0, simulator="mujoco")
    blown = evaluate(
        "pd",
        "A",
        "realistic",
        1,
        0,
        randomize=True,
        randomize_mode=False,
        simulator="mujoco",
        outside_forces=OutsideForces(0.5),
    )

    assert calm["scenarios_hash"] == text_hash([json.loads(load_sim_config())["scenarios_toml"]])
    assert blown["scenarios_hash"] != calm["scenarios_hash"]
    assert (calm["randomize_mode"], blown["randomize_mode"]) == (True, False)


def test_a_drop_on_mujoco_reports_how_it_moved_just_before_its_first_contact():
    config = load_sim_config()
    flights = MujocoEval("off", config, CARS, 0)
    cars = MujocoCars(CARS, config, threads=2)
    cars.place(flights)
    widths = dict(mujoco_row_fields())
    names = list(widths)
    ends = dict(zip(names, np.cumsum(list(widths.values())), strict=True))

    def field(row: np.ndarray, name: str) -> np.ndarray:
        return row[ends[name] - widths[name] : ends[name]]

    def touches(row: np.ndarray) -> bool:
        contacts = field(row, "contacts").reshape(-1, 9)[: int(field(row, "contact_count")[0])]
        # The rules count a body point as touching within 5 mm (contacts.rs).
        return bool(field(row, "wheel_contact").any() or (contacts[:, 3] <= 0.005).any())

    first_contact: list[np.ndarray | None] = [None] * CARS
    while flights.stepping():
        commands, active = flights.begin_physics_step()
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
        for car in np.flatnonzero(active):
            if first_contact[car] is None and touches(cars.rows[car]):
                first_contact[car] = cars.rows[car].copy()

    episodes = json.loads(flights.report())["episodes"]
    for episode, row in zip(episodes, first_contact, strict=True):
        assert row is not None
        falling = -field(row, "linear_velocity_before_step_m_s")[1]
        spin = np.linalg.norm(field(row, "angular_velocity_before_step_rad_s"))
        assert episode["touchdown_fall_m_s"] == pytest.approx(falling, abs=1e-4)
        assert episode["touchdown_spin_rad_s"] == pytest.approx(spin, abs=1e-4)


def small_config(tmp_path: Path, **changes: object) -> Path:
    """The base config shrunk to a few seconds on flat ground without randomization."""
    config = yaml.safe_load((CONFIGS_DIR / "train" / "base.yaml").read_text())
    config.update({"total_steps": 4096, "stages": ["A"], "randomize": False})
    config["ppo"].update({"n_envs": 8, "n_steps": 128, "batch_size": 256, "n_epochs": 2})
    config["checkpoint"].update({"every_steps": 2048, "eval_episodes": 4})
    config.update(changes)
    path = tmp_path / "mujoco.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


def test_a_short_ppo_run_on_mujoco_writes_a_checkpoint_scored_in_mujoco(tmp_path, monkeypatch):
    from ninelives import rollout

    used = []
    real = rollout.batched_sim
    monkeypatch.setattr(
        rollout, "batched_sim", lambda name, *a: used.append(name) or real(name, *a)
    )
    config = small_config(tmp_path, simulator="mujoco")

    state = train(["--config", str(config), "--run-id", "run", "--runs-dir", str(tmp_path)])

    assert state.steps >= 4096
    assert (tmp_path / "run" / "best" / "model.zip").is_file()
    assert used and set(used) == {"mujoco"}
    saved = json.loads((tmp_path / "run" / "latest" / "state.json").read_text())
    assert saved["steps"] == state.steps


def test_a_short_run_with_all_six_stages_flies_each_and_writes_a_checkpoint(tmp_path, monkeypatch):
    flown = set()
    real = MujocoBatchedSim.step

    def step(self: MujocoBatchedSim, actions: np.ndarray) -> tuple:
        result = real(self, actions)
        flown.update(json.loads(row)["stage"] for row in result[4]["episode"] if row)
        return result

    monkeypatch.setattr(MujocoBatchedSim, "step", step)
    # Every stage from the start, with random cars and wind, and enough steps for the
    # longest episodes (45 s) to end.
    base = yaml.safe_load((CONFIGS_DIR / "train" / "base.yaml").read_text())
    curriculum = {
        **base["curriculum"],
        "start_at_hardest": True,
        "stage_weights": dict.fromkeys("ABCDEF", 1.0),
    }
    config = small_config(
        tmp_path,
        simulator="mujoco",
        stages=["A", "B", "C", "D", "E", "F"],
        randomize=True,
        curriculum=curriculum,
        total_steps=49152,
        ppo={**base["ppo"], "n_envs": 16, "n_steps": 512, "batch_size": 512, "n_epochs": 1},
        checkpoint={**base["checkpoint"], "every_steps": 49152, "eval_episodes": 2},
    )

    state = train(["--config", str(config), "--run-id", "run", "--runs-dir", str(tmp_path)])

    assert state.steps >= 49152
    assert (tmp_path / "run" / "best" / "model.zip").is_file()
    assert flown == {"A", "B", "C", "D", "E", "F"}


def test_a_tracked_mujoco_run_stores_eval_reports_from_mujoco(tmp_path):
    mlflow = pytest.importorskip("mlflow")
    config = small_config(tmp_path, simulator="mujoco", total_steps=1024)
    store = tmp_path / "store"
    args = ["--config", str(config), "--run-id", "run", "--runs-dir", str(tmp_path)]

    train([*args, "--mlflow", str(store)])

    client = mlflow.MlflowClient(f"sqlite:///{store / 'mlflow.db'}")
    run_id = (tmp_path / "run" / "mlflow_run_id").read_text().strip()
    report = client.download_artifacts(run_id, "eval/eval_ai_A_realistic.json", str(tmp_path))
    assert json.loads(Path(report).read_text())["simulator"] == "mujoco"


def test_an_unknown_simulator_is_refused(tmp_path):
    path = small_config(tmp_path, simulator="bullet")

    with pytest.raises(ValueError, match="simulator must be"):
        load_train_config(path)


def test_what_mujoco_lacks_is_refused_by_the_sim_too():
    env = NineLivesVecEnv(1, simulator="mujoco")
    with pytest.raises(ValueError, match="play moments"):
        env.sim.set_play_moments("", 0.5)


def test_only_mujoco_holds_boost():
    with pytest.raises(ValueError, match="holds Boost"):
        evaluate("pd", "A", "realistic", 1, 0, boost=True)


def drawn_cars(config: str, seeds: int = CARS) -> tuple[list[dict], np.ndarray, np.ndarray]:
    """The MuJoCo cars of the eval episodes 0 to `seeds`, as their models hold them, with
    the rows the Rust rules drew and which of them are not the plain car."""
    flights = MujocoEval("off", config, seeds, 0)
    cars = MujocoCars(seeds, config, threads=2)
    _, _, drawn, rows, *_ = flights.placements()
    cars.place(flights)
    return [cars.batch.car(index) for index in range(seeds)], drawn, rows


def car_fields(row: np.ndarray) -> dict[str, np.ndarray]:
    ends = np.cumsum([width for _, width in mujoco_car_fields()])[:-1]
    return dict(zip([name for name, _ in mujoco_car_fields()], np.split(row, ends), strict=True))


def test_the_mujoco_car_holds_the_values_the_rust_rules_drew():
    cars, drawn, rows = drawn_cars(load_sim_config(randomize=True))

    assert drawn.all()
    for car, row in zip(cars, rows, strict=True):
        for name, values in car_fields(row).items():
            # Read back from the model's mass properties, frictions and nozzle forces.
            np.testing.assert_allclose(np.ravel(car[name]), values, rtol=1e-5, atol=1e-6)
    masses = {round(car["mass_kg"]) for car in cars}
    assert len(masses) > CARS // 2, "the cars are all alike"


def test_the_same_seed_gives_the_same_car():
    config = load_sim_config(randomize=True)

    np.testing.assert_array_equal(drawn_cars(config)[2], drawn_cars(config)[2])


def test_without_randomization_every_car_is_the_plain_one():
    cars, drawn, _ = drawn_cars(load_sim_config())

    assert not drawn.any()
    assert all(car == cars[0] for car in cars)


@pytest.mark.parametrize(
    ("change", "name", "expected"),
    [
        ({"mass_factor": 1.5}, "mass_kg", lambda plain: 1.5 * plain),
        ({"tyre_grip_factor": 0.5}, "friction_slip", lambda plain: 0.5 * plain),
        ({"stuck_nozzle": "L_RL"}, "max_force_n", lambda plain: [*plain[:2], 0.0, *plain[3:]]),
    ],
)
def test_a_fixed_change_reaches_the_mujoco_car_and_nothing_else_moves(change, name, expected):
    plain = drawn_cars(load_sim_config(), 1)[0][0]

    car = drawn_cars(load_sim_config(change=change), 1)[0][0]

    np.testing.assert_allclose(car.pop(name), expected(plain.pop(name)), rtol=1e-5)
    for field, value in plain.items():
        np.testing.assert_allclose(car[field], value, rtol=1e-3, atol=1e-6)


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (lambda: load_sim_config(change={"mass_factor": 0.0}), "factor"),
        (lambda: load_sim_config(change={"delay_steps": 61}), "delay"),
        (lambda: load_sim_config(change={"stuck_nozzle": "TOP"}), "no nozzle"),
        (lambda: load_sim_config(change={"wings": 2}), "unknown variant"),
        (lambda: load_sim_config(randomize=True, change={"mass_factor": 1.1}), "randomize"),
    ],
)
def test_a_change_that_cannot_be_flown_is_refused(config, message):
    with pytest.raises(ValueError, match=message):
        MujocoEval("off", config(), 1, 0)


def test_only_a_mujoco_eval_takes_a_fixed_change():
    config = load_sim_config(change={"mass_factor": 1.1})

    for run in (
        lambda: run_eval("off", config, 1, 0),
        lambda: BatchedSim(1, config, 0),
        lambda: MujocoEpisodes(1, config, 0, 1),
    ):
        with pytest.raises(ValueError, match="MuJoCo eval"):
            run()


def test_bad_arrays_and_calls_out_of_order_are_refused():
    sim = batched_sim("mujoco", 2, load_sim_config(), 0, threads=1)
    with pytest.raises(ValueError, match="reset"):
        sim.step(np.zeros((2, 10), np.float32))
    sim.reset()
    with pytest.raises(ValueError, match="shape"):
        sim.step(np.zeros((3, 10), np.float32))
    with pytest.raises(TypeError):
        sim.cars.batch.step(
            no_commands(2).astype(np.float64), np.array([True, True]), sim.cars.rows
        )
    with pytest.raises(ValueError, match="rows must have shape"):
        sim.cars.batch.step(no_commands(2), np.array([True, True]), sim.cars.rows[:1])
    with pytest.raises(ValueError, match="commands must have shape"):
        sim.cars.batch.step(np.zeros((2, 10), np.float32), np.array([True] * 2), sim.cars.rows)


def test_the_speed_report_covers_every_path_and_counts_car_steps(tmp_path):
    from ninelives.measure_mujoco_batch import PATHS, main

    out = tmp_path / "speed.json"

    main(
        ["--cars", "2", "--repeats", "1", "--seconds", "0.05", "--threads", "2", "--out", str(out)]
    )

    report = json.loads(out.read_text())
    assert list(report["results"]) == list(PATHS)
    for results in report["results"].values():
        run = results[0]["repeats"][0]
        assert results[0]["cars"] == 2
        assert run["steps"] % 2 == 0
        assert run["steps_per_second"] == run["steps"] / run["seconds"]


def test_a_car_row_the_simulator_cannot_build_is_refused_by_car():
    config = load_sim_config(randomize=True)
    flights = MujocoEval("off", config, 2, 0)
    cars = MujocoCars(2, config, threads=1)
    mask, placements, drawn, rows, *_ = flights.placements()
    rows[1, 0] = 1.0  # mass_kg: less than the wheels and hubs

    with pytest.raises(ValueError, match="car 1: drawn car"):
        cars.batch.place(mask, placements, drawn, rows)
    with pytest.raises(ValueError, match="both"):
        cars.batch.place(mask, placements, drawn)
    with pytest.raises(ValueError, match="cars must have shape"):
        cars.batch.place(mask, placements, drawn, rows[:1])
    with pytest.raises(ValueError, match="no car"):
        cars.batch.car(2)
    with pytest.raises(ValueError, match="no car"):
        cars.batch.scene_xml(2)
    with pytest.raises(ValueError, match="course is given for car 2"):
        cars.batch.place(mask, placements, drawn, rows, [(2, [], [], [])])


def test_a_mujoco_report_carries_the_cars_physics_fingerprint():
    report = evaluate("pd", "B", "arcade", 1, 0, simulator="mujoco")

    assert report["physics_fingerprint"] == car_fingerprint("current").to_dict()
    assert "physics_fingerprint" not in evaluate("pd", "B", "arcade", 1, 0)

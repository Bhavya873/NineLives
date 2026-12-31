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
from ninelives.sim_config import CONFIGS_DIR, load_sim_config
from ninelives.train import train
from ninelives.train_config import load_train_config
from ninelives_sim import BatchedSim, MujocoEpisodes, MujocoEval, mujoco_row_fields

ninelives_mujoco = pytest.importorskip("ninelives_mujoco")

from ninelives.mujoco_batch import MujocoCars  # noqa: E402

CARS = 16


def test_both_modules_lay_out_a_row_the_same_way():
    assert [tuple(field) for field in ninelives_mujoco.ROW_FIELDS] == mujoco_row_fields()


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

    mask, placements = episodes.placements()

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
    placement = np.array([position + rotation + linear + angular + [100.0]], np.float32)
    cars.batch.place(np.array([True]), placement)

    cars.batch.step(np.zeros((1, 10), np.float32), np.array([True]), cars.rows)

    row = cars.rows[0]
    # One step moves the car little; it started with the velocities placed.
    np.testing.assert_allclose(row[:3], position, atol=0.05)
    np.testing.assert_allclose(row[3:7], rotation, atol=0.01)
    np.testing.assert_allclose(row[13:19], linear + angular, atol=1e-5)
    assert row[37] == 100.0


def fly(threads: int, steps: int = 400) -> list[np.ndarray]:
    """Every output of `steps` control steps with seeded random actions, resets included."""
    sim = batched_sim("mujoco", CARS, load_sim_config(), 7, threads=threads)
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


def test_the_same_seed_gives_the_same_result_on_1_and_8_threads():
    one, eight = fly(1), fly(8)

    for expected, actual in zip(one, eight, strict=True):
        np.testing.assert_array_equal(actual, expected)


def test_an_eval_on_mujoco_names_the_simulator_and_repeats_exactly():
    first = evaluate("pd", "A", "realistic", 12, 0, simulator="mujoco")
    second = evaluate("pd", "A", "realistic", 12, 0, simulator="mujoco")

    assert first == second
    assert first["simulator"] == "mujoco"
    assert [row["seed"] for row in first["episodes"]] == list(range(12))
    assert "simulator" not in evaluate("pd", "A", "realistic", 1, 0)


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
        contacts = field(row, "contacts").reshape(-1, 5)[: int(field(row, "contact_count")[0])]
        # The rules count a body point as touching within 5 mm (contacts.rs).
        return bool(field(row, "wheel_contact").any() or (contacts[:, 3] <= 0.005).any())

    first_contact: list[np.ndarray | None] = [None] * CARS
    while flights.stepping():
        throttles, active = flights.begin_physics_step()
        cars.batch.step(throttles, active, cars.rows)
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


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"randomize": True}, "randomize"),
        ({"stages": ["A", "C"]}, "stage other than A and B"),
        ({"simulator": "bullet"}, "simulator must be"),
    ],
)
def test_a_config_mujoco_cannot_train_is_refused(tmp_path, changes, message):
    path = small_config(tmp_path, **{"simulator": "mujoco", **changes})

    with pytest.raises(ValueError, match=message):
        load_train_config(path)


def test_what_mujoco_lacks_is_refused_by_the_sim_too():
    with pytest.raises(ValueError, match="randomization"):
        batched_sim("mujoco", 1, load_sim_config(randomize=True), 0)
    with pytest.raises(ValueError, match="stages A and B"):
        batched_sim("mujoco", 1, load_sim_config(stage="D"), 0)
    env = NineLivesVecEnv(1, simulator="mujoco")
    with pytest.raises(ValueError, match="stages A and B"):
        env.set_stage_and_level("C", 0)
    with pytest.raises(ValueError, match="play moments"):
        env.sim.set_play_moments("", 0.5)


def test_bad_arrays_and_calls_out_of_order_are_refused():
    sim = batched_sim("mujoco", 2, load_sim_config(), 0, threads=1)
    with pytest.raises(ValueError, match="reset"):
        sim.step(np.zeros((2, 10), np.float32))
    sim.reset()
    with pytest.raises(ValueError, match="shape"):
        sim.step(np.zeros((3, 10), np.float32))
    with pytest.raises(TypeError):
        sim.cars.batch.step(np.zeros((2, 10)), np.array([True, True]), sim.cars.rows)
    with pytest.raises(ValueError, match="rows must have shape"):
        sim.cars.batch.step(
            np.zeros((2, 10), np.float32), np.array([True, True]), sim.cars.rows[:1]
        )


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

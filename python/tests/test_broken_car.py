"""A car MuJoCo breaks: its episode ends with no reward and the others do not notice,
training goes on up to a limit, the saved case breaks the same way again, and an eval
counts it apart from crashes. Skipped without the C++ build."""

import csv
import dataclasses
import json
import re
import shutil

import numpy as np
import pytest
import yaml

pytest.importorskip("ninelives_mujoco")

from ninelives import env, fault_cases, replay_fault  # noqa: E402
from ninelives.callbacks import check_fault_limit  # noqa: E402
from ninelives.curriculum import Curriculum  # noqa: E402
from ninelives.env import NineLivesVecEnv, batched_sim  # noqa: E402
from ninelives.eval import evaluate, write_report  # noqa: E402
from ninelives.fault_cases import read_case  # noqa: E402
from ninelives.mujoco_batch import MujocoBatchedSim, MujocoCars  # noqa: E402
from ninelives.run_files import RunState  # noqa: E402
from ninelives.saved_scenarios import SavedScenario  # noqa: E402
from ninelives.setup_loader import load_setup  # noqa: E402
from ninelives.sim_config import CONFIGS_DIR, load_sim_config  # noqa: E402
from ninelives.train import train  # noqa: E402
from ninelives_sim import MujocoEval  # noqa: E402

CARS = 8
BROKEN = 3


def break_car(cars: MujocoCars, car: int) -> None:
    """Places `car` at a speed MuJoCo refuses on its next step."""
    count = cars.batch.cars
    mask = np.zeros(count, bool)
    mask[car] = True
    placements = np.zeros((count, 15), np.float32)
    # Height, the rotation's w, the speed along x and the air in the tank.
    placements[car, [1, 6, 7, 13]] = 5.0, 1.0, 1e12, 260.0
    cars.batch.place(mask, placements)


def sim_of(cars: int, threads: int) -> MujocoBatchedSim:
    config = load_sim_config(randomize=True)
    return batched_sim("mujoco", cars, config, 7, threads=threads)


def fly(threads: int, actions: np.ndarray, break_at: int | None = None) -> list[tuple]:
    """Every step of `CARS` cars fed `actions`, one of them broken before `break_at`."""
    sim = sim_of(CARS, threads)
    sim.reset()
    steps = []
    for number, row in enumerate(actions):
        if number == break_at:
            break_car(sim.cars, BROKEN)
        steps.append(sim.step(row))
    return steps


def actions_for(steps: int) -> np.ndarray:
    return np.random.default_rng(1).uniform(-1.5, 0.5, (steps, CARS, 10)).astype(np.float32)


@pytest.mark.parametrize("threads", [1, 8])
def test_a_broken_car_leaves_the_others_bit_for_bit_and_flies_again_as_new(threads):
    actions, break_at = actions_for(800), 30
    whole = fly(threads, actions)
    broken = fly(threads, actions, break_at)

    others = [car for car in range(CARS) if car != BROKEN]
    for expected, actual in zip(whole, broken, strict=True):
        for before, after in zip(expected[:4], actual[:4], strict=True):
            np.testing.assert_array_equal(after[others], before[others])
        for name in ("done", "terminal_obs", "reward_terms"):
            np.testing.assert_array_equal(actual[4][name][others], expected[4][name][others])
        assert [actual[4]["episode"][car] for car in others] == [
            expected[4]["episode"][car] for car in others
        ]
    assert [len(step[4]["faults"]) for step in broken].count(1) == 1
    first_obs, rewards, terminated, truncated, info = broken[break_at]
    (fault,) = info["faults"]
    assert (fault.car, fault.stage, len(fault.actions)) == (BROKEN, "A", break_at + 1)
    np.testing.assert_array_equal(fault.actions, actions[: break_at + 1, BROKEN])
    assert rewards[BROKEN] == 0.0 and not info["reward_terms"][BROKEN].any()
    assert terminated[BROKEN] and not truncated[BROKEN]
    assert info["done"][BROKEN] and info["episode"][BROKEN] is None

    # Its next episode, flown again by a car that never broke.
    after = broken[break_at + 1 :]
    end = next(number for number, step in enumerate(after) if step[4]["done"][BROKEN])
    row = json.loads(after[end][4]["episode"][BROKEN])
    new = sim_of(1, 1)
    np.testing.assert_array_equal(
        new.reset(np.array([row["seed"]], np.uint64))[0], first_obs[BROKEN]
    )
    for number in range(end + 1):
        observations, rewards, *_, info = new.step(
            actions[break_at + 1 + number, BROKEN : BROKEN + 1]
        )
        assert rewards[0] == after[number][1][BROKEN]
        if number < end:
            np.testing.assert_array_equal(observations[0], after[number][0][BROKEN])
    # Each then starts the next episode of its own stream.
    np.testing.assert_array_equal(info["terminal_obs"][0], after[end][4]["terminal_obs"][BROKEN])


def test_the_survival_bonus_skips_a_faulted_step():
    vec = NineLivesVecEnv(2, simulator="mujoco", survival_bonus=5.0)
    vec.reset()
    break_car(vec.sim.cars, 1)
    vec.step_async(np.full((2, 10), -1.0, np.float32))

    _, rewards, dones, infos = vec.step_wait()

    # Car 1 was upright (the first level tilts at most 30 degrees), yet earns no bonus.
    assert infos[1]["terminal_observation"][env.GRAVITY_Y_OBS] < -env.UPRIGHT_ALIGNMENT
    assert rewards[1] == 0.0 and dones[1]
    assert infos[1]["nl_fault"].car == 1 and "nl_episode" not in infos[1]


# 8 cars and 64 steps each per update.
TINY = {
    "stages.list": ["A"],
    "ppo.n_envs": CARS,
    "ppo.n_steps": 64,
    "ppo.batch_size": 128,
    "ppo.n_epochs": 1,
    "run.total_steps": 1024,
    "run.checkpoint.every_steps": 512,
    "run.checkpoint.eval_episodes": 2,
}


def setup_file(tmp_path, name: str, **values):
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump({"parts": {}, "set": {**TINY, **values}}))
    return path


def run_arguments(tmp_path, config, *more):
    return ["--config", str(config), "--run-id", "run", "--runs-dir", str(tmp_path), *more]


@pytest.mark.parametrize("threads", [1, 8])
def test_training_goes_on_past_a_broken_car(tmp_path, monkeypatch, threads):
    monkeypatch.setattr(env, "performance_cores", lambda: threads)
    real, calls = MujocoBatchedSim.step, []

    def step(self, actions):
        # The tenth step of the training cars, not of an eval's.
        if self.num_envs == CARS:
            calls.append(None)
            if len(calls) == 10:
                break_car(self.cars, BROKEN)
        return real(self, actions)

    monkeypatch.setattr(MujocoBatchedSim, "step", step)

    state = train(run_arguments(tmp_path, setup_file(tmp_path, "tiny")))

    assert state.steps >= 1024 and state.simulator_faults == 1
    assert state.episodes_ended >= 1
    saved = json.loads((tmp_path / "run" / "latest" / "state.json").read_text())
    assert saved["simulator_faults"] == 1
    (case,) = (tmp_path / "run" / "faults").glob("*.json")
    assert read_case(case).car == BROKEN


# A plate that kicks every car past what MuJoCo will step, once the car reaches it.
KICKING_PLATE = {
    "stages.list": ["F"],
    "stages.weights.F": 1.0,
    "obstacles.stage_f.strength": [1e12, 1e12],
    "obstacles.widening.stage_f.strength": [1e12, 1e12],
}


def test_too_many_faults_stop_the_run_and_a_saved_one_breaks_the_same_way_again(tmp_path, capsys):
    good = setup_file(tmp_path, "good", **{"stages.list": ["F"], "stages.weights.F": 1.0})
    train(run_arguments(tmp_path, good))
    latest = tmp_path / "run" / "latest"
    before = {path.name: path.read_bytes() for path in latest.iterdir()}

    kicked = setup_file(tmp_path, "kicked", **{**KICKING_PLATE, "run.total_steps": 100_000})
    with pytest.raises(SystemExit, match=r"in \d+ of \d+ episodes, above max_fault_share 0.001"):
        train(run_arguments(tmp_path, kicked, "--resume"))

    assert {path.name: path.read_bytes() for path in latest.iterdir()} == before
    cases = sorted((tmp_path / "run" / "faults").glob("*.json"))
    case = read_case(cases[0])
    assert case.stage == "F" and len(case.actions) > 1, "the plate is some steps ahead"
    # The case and the settings beside it are all a replay needs.
    moved = tmp_path / "elsewhere"
    shutil.copytree(cases[0].parent, moved)
    capsys.readouterr()

    assert replay_fault.main([str(moved / cases[0].name)]) == 0
    assert f"the same fault again on control step {len(case.actions)}" in capsys.readouterr().out

    changed = json.loads(cases[0].read_text())
    changed["actions"] = changed["actions"][:1]
    (moved / cases[0].name).write_text(json.dumps(changed))
    assert replay_fault.main([str(moved / cases[0].name)]) == 1


def test_a_broken_saved_scenario_is_logged_by_its_own_seed(monkeypatch, caplog):
    real = MujocoCars.fly

    def fly_one_broken(self, rules, *args, **kwargs):
        if isinstance(rules, MujocoEval) and "on_fault" in kwargs:
            break_car(self, 1)
        real(self, rules, *args, **kwargs)

    config = load_sim_config(stage="G")
    saved = [
        SavedScenario.of(str(seed), MujocoEval("off", config, 1, seed).scenario_jsons()[0])
        for seed in (20_000_007, 20_000_003)
    ]
    monkeypatch.setattr(MujocoCars, "fly", fly_one_broken)

    evaluate("pd", "G", "realistic", 2, 20_000_003, simulator="mujoco", scenarios=saved)

    assert "episode seed 20000003:" in caplog.text


def test_a_saved_scenario_stage_fault_breaks_the_same_way_again(tmp_path, capsys):
    setup = load_setup(CONFIGS_DIR / "train" / "scenarios.yaml").config
    # Only flip plates, each far past what MuJoCo will step.
    catalogue = setup.inputs.obstacles_toml.replace(
        "strength = [1.0, 3.0]", "strength = [1e12, 1e12]"
    )
    for obstacle in (
        "ramp",
        "kicker",
        "kick_plate",
        "halfpipe",
        "table_top",
        "slippery_patch",
        "split_grip_road",
    ):
        catalogue, count = re.subn(
            rf"(\[{obstacle}\]\n.*?enabled = )true", r"\g<1>false", catalogue, flags=re.S
        )
        assert count == 1
    inputs = dataclasses.replace(setup.inputs, obstacles_toml=catalogue)
    config = dataclasses.replace(setup, inputs=inputs)
    sim = batched_sim("mujoco", 1, fault_cases.training_sim_config(config, "G"), 7, threads=1)
    sim.reset()
    faults = []
    for _ in range(1200):
        faults = sim.step(np.zeros((1, 10), np.float32))[4]["faults"]
        if faults:
            break
    (fault,) = faults

    case = fault_cases.save_case(tmp_path, config, fault, run_steps=0)

    assert read_case(case).stage == "G"
    assert replay_fault.main([str(case)]) == 0
    assert "the same fault again" in capsys.readouterr().out


@pytest.mark.parametrize("text", ["not json", '{"car": 1}', "[]"])
def test_a_damaged_case_is_refused(tmp_path, text):
    path = tmp_path / "case.json"
    path.write_text(text)

    with pytest.raises(SystemExit, match="not a saved fault"):
        replay_fault.main([str(path)])


@pytest.mark.parametrize(
    ("faults", "episodes", "share", "stops"),
    [
        (1, 1, 0.001, False),
        (2, 2, 0.001, True),
        (2, 2000, 0.001, False),
        (3, 2000, 0.001, True),
        (1, 5, 0.0, False),
        (2, 5000, 0.0, True),
    ],
)
def test_the_limit_is_a_share_of_the_episodes_and_one_fault_never_stops(
    tmp_path, faults, episodes, share, stops
):
    state = RunState(0, 0, Curriculum(["A"], {"A": 1.0}, {"A": 1}, 1, 0.5), 0.0, 0.0)
    state.simulator_faults, state.episodes_ended = faults, episodes

    if stops:
        with pytest.raises(SystemExit, match="replay_fault"):
            check_fault_limit(state, share, tmp_path / "case.json")
    else:
        check_fault_limit(state, share, tmp_path / "case.json")


def test_a_limit_outside_0_to_1_is_refused(tmp_path):
    with pytest.raises(ValueError, match="max_fault_share must be between 0 and 1"):
        train(run_arguments(tmp_path, setup_file(tmp_path, "bad", **{"run.max_fault_share": 2})))


def test_an_eval_counts_a_broken_car_as_a_fault_and_not_a_success_or_crash(tmp_path, monkeypatch):
    real = MujocoCars.fly

    def fly_one_broken(self, rules, *args, **kwargs):
        if isinstance(rules, MujocoEval) and "on_fault" in kwargs:
            break_car(self, 1)
        real(self, rules, *args, **kwargs)

    monkeypatch.setattr(MujocoCars, "fly", fly_one_broken)

    report = evaluate("pd", "A", "realistic", 4, 0, simulator="mujoco")

    rows = report["episodes"]
    assert ["simulator_fault" in row for row in rows] == [False, True, False, False]
    assert rows[1]["simulator_fault"] is True
    assert rows[1]["success"] is False and rows[1]["crash_cause"] is None
    assert report["summary"]["simulator_faults"] == 1
    assert report["summary"]["episodes"] == 4
    with write_report(report, tmp_path).with_suffix(".csv").open() as file:
        assert [row["simulator_fault"] for row in csv.DictReader(file)] == ["", "True", "", ""]

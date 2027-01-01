"""Training and eval cars on MuJoCo: the C++ batch (`ninelives_mujoco`, built from cpp/)
moves them and the Rust rules (`ninelives_sim`) judge them, so observations, rewards and
episode ends are the same code as on Rapier. Python only carries arrays between the two:
one command per car one way, one row of state per car the other. A reset also carries the
solids of each car's course.

`ninelives_mujoco` is imported when a MuJoCo simulation is made, so nothing else needs
the C++ build.
"""

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np

from ninelives.recording import RunRecording
from ninelives.saved_scenarios import SavedScenario, write_scenarios
from ninelives.sim_config import DEFAULT_CAR, car_files
from ninelives_sim import (
    MujocoEpisodes,
    MujocoEval,
    mujoco_car_fields,
    mujoco_command_fields,
    mujoco_control_fields,
    mujoco_row_fields,
    nozzle_names,
    text_hash,
)

BUILD_HINT = (
    'simulator "mujoco" needs the C++ module: build it (CONTRIBUTING.md, `cmake --build '
    "build/cpp`) and put build/cpp/python on PYTHONPATH"
)


def load_mujoco_module() -> ModuleType:
    """`ninelives_mujoco`, checked against the Rust rules' row layouts."""
    try:
        import ninelives_mujoco
    except ImportError as error:
        raise ImportError(f"{BUILD_HINT} ({error})") from error
    for name, theirs, ours in (
        ("state", ninelives_mujoco.ROW_FIELDS, mujoco_row_fields()),
        ("drawn car", ninelives_mujoco.CAR_FIELDS, mujoco_car_fields()),
        ("command", ninelives_mujoco.COMMAND_FIELDS, mujoco_command_fields()),
        ("control", ninelives_mujoco.CONTROL_FIELDS, mujoco_control_fields()),
    ):
        if [tuple(field) for field in theirs] != ours:
            raise ImportError(
                f"ninelives_mujoco and ninelives_sim disagree on the layout of the {name} "
                "row: rebuild both from the same checkout"
            )
    return ninelives_mujoco


def car_urdf(car: str = DEFAULT_CAR) -> str:
    """The car model the C++ simulator loads."""
    return car_files(car).urdf.read_text()


class MujocoCars:
    """The C++ cars and the array their state comes back in."""

    def __init__(
        self,
        cars: int,
        config_json: str,
        threads: int,
        urdf: str | None = None,
        mujoco_steps_per_tick: int = 1,
    ) -> None:
        """`urdf` is the car model; without it, the default car's. More than one
        `mujoco_steps_per_tick` shows how far an answer depends on the step size."""
        self.module = load_mujoco_module()
        config = json.loads(config_json)
        self.batch = self.module.Batch(
            urdf=urdf or car_urdf(),
            vehicle_toml=config["vehicle_toml"],
            modes_toml=config["modes_toml"],
            scenarios_toml=config["scenarios_toml"],
            mode=config["mode"],
            cars=cars,
            threads=threads,
            mujoco_steps_per_tick=mujoco_steps_per_tick,
        )
        width = sum(size for _, size in mujoco_row_fields())
        self.rows = np.zeros((cars, width), dtype=np.float32)

    def place(self, rules: MujocoEpisodes | MujocoEval) -> None:
        """Puts the cars whose episodes just began where the rules start them, each as the
        car its episode drew, on its episode's course."""
        self.batch.place(*rules.placements())

    def fly(
        self,
        rules: MujocoEpisodes | MujocoEval,
        recorder: Any = None,  # noqa: ANN401 - ninelives_mujoco.Recorder
        watch: Callable[[np.ndarray, np.ndarray], None] | None = None,
    ) -> None:
        """Physics steps until the rules need no more. A `recorder` (eval only) is given
        every step once the rules have judged it, and `watch` is called then with the
        step's commands and which cars took it; their state is in `rows`."""
        while rules.stepping():
            commands, active = rules.begin_physics_step()
            self.batch.step(commands, active, self.rows, recorder)
            rules.finish_physics_step(self.rows)
            if recorder is not None:
                recorder.push(active, *rules.control_records(active))
            if watch is not None:
                watch(commands, active)


class MujocoBatchedSim:
    """`ninelives_sim.BatchedSim`'s interface over MuJoCo cars, with no residual or Hybrid
    control."""

    def __init__(
        self, n_envs: int, config_json: str, seed: int, threads: int, urdf: str | None = None
    ) -> None:
        self.episodes = MujocoEpisodes(n_envs, config_json, seed, threads)
        self.cars = MujocoCars(n_envs, config_json, threads, urdf)
        self.num_envs = n_envs

    def action_size(self) -> int:
        """One action per nozzle."""
        return len(nozzle_names())

    def reset(self, seeds: np.ndarray | None = None) -> np.ndarray:
        """A new episode in every env; the first observations."""
        observations = self.episodes.reset(seeds)
        self.cars.place(self.episodes)
        return observations

    def step(self, actions: np.ndarray) -> tuple[Any, ...]:
        """One control step: observations, rewards, terminated, truncated, info."""
        self.episodes.start_step(actions)
        self.cars.fly(self.episodes)
        result = self.episodes.finish_step()
        self.cars.place(self.episodes)
        return result

    def hold_buttons(self, held: list[tuple[bool, bool]]) -> None:
        """Sets the (Hop, Boost) buttons each car holds down from the next step on."""
        self.episodes.hold_buttons(held)

    def reseed(self, seed: int) -> None:
        self.episodes.reseed(seed)

    def level_count(self, stage: str) -> int:
        return self.episodes.level_count(stage)

    def set_stage_and_level(self, stage: str, level: int) -> None:
        self.episodes.set_stage_and_level(stage, level)

    def set_stage_mix(self, mix: list[tuple[str, float, int]]) -> None:
        self.episodes.set_stage_mix(mix)

    def set_play_moments(self, moments_jsonl: str, share: float) -> None:
        raise ValueError('simulator "mujoco" does not support play moments yet')


def run_mujoco_eval(
    controller: str,
    config_json: str,
    episodes: int,
    first_seed: int,
    policy_json: str | None = None,
    *,
    threads: int,
    recording: RunRecording | None = None,
    urdf: str | None = None,
    boost: bool = False,
    scenarios: Sequence[SavedScenario] | None = None,
    save_scenarios: Path | None = None,
) -> str:
    """`ninelives_sim.run_eval` on MuJoCo: the same report, as JSON. With `recording`,
    also writes its runs; if that fails, this raises and returns no report. `urdf` must
    be of the car `config_json` was built for (without it, the default car). With `boost`,
    every car holds Boost for its whole episode. With `scenarios` (stage G), one car flies
    each saved file and `episodes` and `first_seed` are not used. `save_scenarios` is the
    folder each flown scenario is written to."""
    if scenarios is None:
        flights = MujocoEval(
            controller, config_json, episodes, first_seed, policy_json, boost=boost
        )
    else:
        texts = [(scenario.name, scenario.text) for scenario in scenarios]
        flights = MujocoEval.from_scenarios(
            controller, config_json, texts, policy_json, boost=boost
        )
        episodes = len(texts)
    if save_scenarios is not None:
        write_scenarios(save_scenarios, flights.scenario_jsons())
    cars = MujocoCars(episodes, config_json, threads, urdf)
    cars.place(flights)
    recorder = None if recording is None else recording.open(cars.module, cars.batch, flights)
    cars.fly(flights, recorder)
    report = flights.report()
    if recording is not None:
        recording.finish(json.loads(report)["episodes"])
    return report


def mujoco_provenance(urdf: str | None = None) -> dict[str, str]:
    """What a MuJoCo result must record besides the Rapier one's hashes."""
    import mujoco

    return {
        "simulator": "mujoco",
        "mujoco_version": mujoco.__version__,
        "car_model_hash": text_hash([urdf or car_urdf()]),
    }

"""Training and eval cars on MuJoCo: the C++ batch (`ninelives_mujoco`, built from cpp/)
moves them and the Rust rules (`ninelives_sim`) judge them, so observations, rewards and
episode ends are the same code as on Rapier. Python only carries arrays between the two:
throttles one way, one row of state per car the other.

`ninelives_mujoco` is imported when a MuJoCo simulation is made, so nothing else needs
the C++ build.
"""

import json
from types import ModuleType
from typing import Any

import numpy as np

from ninelives.sim_config import REPO_ROOT
from ninelives_sim import (
    MujocoEpisodes,
    MujocoEval,
    mujoco_row_fields,
    nozzle_names,
    text_hash,
)

BUILD_HINT = (
    'simulator "mujoco" needs the C++ module: build it (CONTRIBUTING.md, `cmake --build '
    "build/cpp`) and put build/cpp/python on PYTHONPATH"
)


def load_mujoco_module() -> ModuleType:
    """`ninelives_mujoco`, checked against the Rust rules' row layout."""
    try:
        import ninelives_mujoco
    except ImportError as error:
        raise ImportError(f"{BUILD_HINT} ({error})") from error
    theirs = [tuple(field) for field in ninelives_mujoco.ROW_FIELDS]
    if theirs != mujoco_row_fields():
        raise ImportError(
            "ninelives_mujoco and ninelives_sim disagree on the layout of a car's row: "
            "rebuild both from the same checkout"
        )
    return ninelives_mujoco


def car_urdf() -> str:
    """The car model the C++ simulator loads."""
    return (REPO_ROOT / "assets" / "car" / "car.urdf").read_text()


class MujocoCars:
    """The C++ cars and the array their state comes back in."""

    def __init__(self, cars: int, config_json: str, threads: int) -> None:
        module = load_mujoco_module()
        config = json.loads(config_json)
        self.batch = module.Batch(
            urdf=car_urdf(),
            vehicle_toml=config["vehicle_toml"],
            modes_toml=config["modes_toml"],
            scenarios_toml=config["scenarios_toml"],
            mode=config["mode"],
            cars=cars,
            threads=threads,
        )
        width = sum(size for _, size in mujoco_row_fields())
        self.rows = np.zeros((cars, width), dtype=np.float32)

    def place(self, rules: MujocoEpisodes | MujocoEval) -> None:
        """Puts the cars whose episodes just began where the rules start them."""
        self.batch.place(*rules.placements())

    def fly(self, rules: MujocoEpisodes | MujocoEval) -> None:
        """Physics steps until the rules need no more."""
        while rules.stepping():
            throttles, active = rules.begin_physics_step()
            self.batch.step(throttles, active, self.rows)
            rules.finish_physics_step(self.rows)


class MujocoBatchedSim:
    """`ninelives_sim.BatchedSim`'s interface over MuJoCo cars. It flies the flat-ground
    stages A and B without randomization, residual or Hybrid control."""

    def __init__(self, n_envs: int, config_json: str, seed: int, threads: int) -> None:
        self.episodes = MujocoEpisodes(n_envs, config_json, seed, threads)
        self.cars = MujocoCars(n_envs, config_json, threads)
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
) -> str:
    """`ninelives_sim.run_eval` on MuJoCo: the same report, as JSON."""
    flights = MujocoEval(controller, config_json, episodes, first_seed, policy_json)
    cars = MujocoCars(episodes, config_json, threads)
    cars.place(flights)
    cars.fly(flights)
    return flights.report()


def mujoco_provenance() -> dict[str, str]:
    """What a MuJoCo result must record besides the Rapier one's hashes."""
    import mujoco

    return {
        "simulator": "mujoco",
        "mujoco_version": mujoco.__version__,
        "car_model_hash": text_hash([car_urdf()]),
    }

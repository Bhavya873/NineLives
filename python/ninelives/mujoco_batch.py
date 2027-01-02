"""Training and eval cars on MuJoCo: the C++ batch (`ninelives_mujoco`, built from cpp/)
moves them and the Rust rules (`ninelives_sim`) judge them, so observations, rewards and
episode ends are the same code as on Rapier. Python only carries arrays between the two:
one command per car one way, one row of state per car the other. A reset also carries the
solids of each car's course.

A car MuJoCo breaks does not stop the others. In training its episode ends with no reward
(`MujocoBatchedSim.step` reports it in `info["faults"]`); in an eval its run is marked a
simulator fault (`run_mujoco_eval`).

`ninelives_mujoco` is imported when a MuJoCo simulation is made, so nothing else needs
the C++ build. PYTHONPATH and the installed packages are searched first, then this
checkout's `build/cpp/python`.
"""

import importlib
import json
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np

from ninelives.recording import RunRecording
from ninelives.saved_scenarios import SavedScenario, write_scenarios
from ninelives.sim_config import DEFAULT_CAR, REPO_ROOT, car_files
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

log = logging.getLogger(__name__)

BUILD_HINT = 'simulator "mujoco" needs the C++ module: build it with scripts/install.sh'
# Where scripts/install.sh and scripts/check.sh build it.
BUILT_MODULE_DIR = REPO_ROOT / "build" / "cpp" / "python"


@dataclass(frozen=True)
class EpisodeFault:
    """A training episode that ended because MuJoCo broke its car, and what flies it
    again."""

    car: int
    # The `mjtWarning` number, the simulator's time in the episode and its message.
    warning: int
    time_s: float
    message: str
    seed: int
    stage: str
    level: int
    # One row of actions per control step, the faulted one last.
    actions: np.ndarray


def _import_mujoco_module() -> ModuleType:
    try:
        return importlib.import_module("ninelives_mujoco")
    except ModuleNotFoundError as error:
        # A module that was found and then failed to import something else is broken.
        if error.name != "ninelives_mujoco":
            raise
    # Appended, so that a module on PYTHONPATH wins.
    if str(BUILT_MODULE_DIR) not in sys.path:
        sys.path.append(str(BUILT_MODULE_DIR))
    return importlib.import_module("ninelives_mujoco")


def load_mujoco_module() -> ModuleType:
    """`ninelives_mujoco`, checked against the Rust rules' row layouts."""
    try:
        ninelives_mujoco = _import_mujoco_module()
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
        on_fault: Callable[[list[Any]], None] | None = None,
    ) -> None:
        """Physics steps until the rules need no more. A `recorder` (eval only) is given
        every step once the rules have judged it, and `watch` is called then with the
        step's commands and which cars took it; their state is in `rows`. A car MuJoCo
        breaks raises `SimulationError`, unless `on_fault` is given: it gets the step's
        broken cars, to end them in `rules`, and the others carry on."""
        while rules.stepping():
            commands, active = rules.begin_physics_step()
            if on_fault is None:
                self.batch.step(commands, active, self.rows, recorder)
            else:
                faults = self.batch.step_isolating_faults(commands, active, self.rows, recorder)
                if faults:
                    on_fault(faults)
                    # Their rows and samples are not this step's.
                    active[[fault.car for fault in faults]] = False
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
        # How many impossible stage G scenarios the training seeds have passed over.
        self.rejected_scenarios = 0

    def action_size(self) -> int:
        """One action per nozzle."""
        return len(nozzle_names())

    def reset(self, seeds: np.ndarray | None = None) -> np.ndarray:
        """A new episode in every env; the first observations."""
        observations = self.episodes.reset(seeds)
        self._log_rejected()
        self.cars.place(self.episodes)
        return observations

    def step(self, actions: np.ndarray) -> tuple[Any, ...]:
        """One control step: observations, rewards, terminated, truncated, info. `info`
        also holds `faults`, the `EpisodeFault`s of the cars MuJoCo broke on it."""
        faults: list[EpisodeFault] = []

        def end_episodes(found: list[Any]) -> None:
            cases = self.episodes.end_faulted([fault.car for fault in found])
            for fault, (seed, stage, level, taken) in zip(found, cases, strict=True):
                log.warning(f"episode seed {seed}, stage {stage}: {fault.message}")
                faults.append(
                    EpisodeFault(
                        fault.car,
                        fault.warning,
                        fault.time_s,
                        fault.message,
                        seed,
                        stage,
                        level,
                        taken,
                    )
                )

        self.episodes.start_step(actions)
        self.cars.fly(self.episodes, on_fault=end_episodes)
        observations, rewards, terminated, truncated, info = self.episodes.finish_step()
        info["faults"] = faults
        self._log_rejected()
        self.cars.place(self.episodes)
        return observations, rewards, terminated, truncated, info

    def _log_rejected(self) -> None:
        seeds = self.episodes.take_rejected_seeds()
        if not seeds:
            return
        self.rejected_scenarios += len(seeds)
        log.info(f"passed over impossible scenario seeds {seeds}, {self.rejected_scenarios} in all")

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
    watcher: Callable[[MujocoCars], Callable[[np.ndarray, np.ndarray], None]] | None = None,
    scenarios: Sequence[SavedScenario] | None = None,
    save_scenarios: Path | None = None,
) -> str:
    """`ninelives_sim.run_eval` on MuJoCo: the same report, as JSON, with the summary's
    `simulator_faults`. A car MuJoCo breaks ends its run there, as neither a success nor a
    crash, and its row has `simulator_fault`. With `recording`,
    also writes its runs; if that fails, this raises and returns no report. `urdf` must
    be of the car `config_json` was built for (without it, the default car). With `boost`,
    every car holds Boost for its whole episode. `watcher` makes a `watch` for
    `MujocoCars.fly` from the eval's cars, e.g. to interfere with them in flight.
    A stage G seed whose scenario is impossible flies no car (the report's
    `rejected_seeds`). With `scenarios` (stage G), one car flies each saved file and
    `episodes` and `first_seed` are not used. `save_scenarios` is the folder each flown scenario is
    written to."""
    if scenarios is None:
        flights = MujocoEval(
            controller, config_json, episodes, first_seed, policy_json, boost=boost
        )
    else:
        texts = [(scenario.name, scenario.text) for scenario in scenarios]
        flights = MujocoEval.from_scenarios(
            controller, config_json, texts, policy_json, boost=boost
        )
    seeds = flights.seeds()
    if save_scenarios is not None:
        write_scenarios(save_scenarios, flights.scenario_jsons())
    cars = MujocoCars(len(seeds), config_json, min(threads, len(seeds)), urdf)
    cars.place(flights)
    recorder = None if recording is None else recording.open(cars.module, cars.batch, flights)

    def end_flights(found: list[Any]) -> None:
        for fault in found:
            log.warning(f"episode seed {seeds[fault.car]}: {fault.message}")
        flights.end_faulted([fault.car for fault in found])

    watch = None if watcher is None else watcher(cars)
    cars.fly(flights, recorder, watch=watch, on_fault=end_flights)
    report = flights.report()
    if recording is not None:
        recording.finish(json.loads(report)["episodes"])
    return report


def refuse_faults(summary: dict[str, Any], flown: str) -> None:
    """For published scores, where a car MuJoCo broke would read as the controller's
    failure: raises ValueError, naming what was `flown`, if an eval's `summary` has one."""
    faults = summary["simulator_faults"]
    if faults:
        raise ValueError(f"{flown}: MuJoCo broke the car in {faults} runs, so nothing is written")


def mujoco_provenance(urdf: str | None = None) -> dict[str, str]:
    """What a MuJoCo result must record besides the Rapier one's hashes."""
    import mujoco

    return {
        "simulator": "mujoco",
        "mujoco_version": mujoco.__version__,
        "car_model_hash": text_hash([urdf or car_urdf()]),
    }

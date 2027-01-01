"""The saved case of a simulator fault in training, `runs/<id>/faults/<steps>-<car>.json`:
the broken episode's seed, stage, level and actions, MuJoCo's warning and what it ran on.
Beside the cases are the run's full settings, once per hash (saved_settings.py).
`ninelives.replay_fault` flies a case again.
"""

import json
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from ninelives.mujoco_batch import EpisodeFault, mujoco_provenance
from ninelives.provenance import provenance
from ninelives.safe_files import write_atomically
from ninelives.saved_settings import save_settings_once, settings_hash
from ninelives.sim_config import load_sim_config
from ninelives.train_config import ALL_STAGE_NAMES, TrainConfig
from ninelives_sim import nozzle_names

FAULTS_DIR = "faults"


@dataclass(frozen=True)
class FaultCase:
    """One saved fault: the file's contents."""

    # The run's step count and the car's place in the batch.
    run_steps: int
    car: int
    # What flies the episode again.
    seed: int
    stage: str
    level: int
    actions: list[list[float]]
    # MuJoCo's warning and the simulator's time in the episode.
    warning: int
    time_s: float
    message: str
    # What it ran on.
    settings_hash: str
    physics_hash: str
    controller_config_hash: str
    car_model_hash: str
    mujoco_version: str
    git_sha: str


def training_sim_config(config: TrainConfig, stage: str) -> str:
    """The sim config a run of `config` trains its MuJoCo cars with."""
    return load_sim_config(
        config.mode,
        stage,
        config.randomize,
        config.reward_overrides,
        randomize_mode=config.randomize_mode,
        randomize_share=config.randomize_share,
        inputs=config.inputs,
    )


def save_case(run_dir: Path, config: TrainConfig, fault: EpisodeFault, run_steps: int) -> Path:
    """Saves `fault` of the run in `run_dir`; returns the case file."""
    folder = run_dir / FAULTS_DIR
    save_settings_once(folder, config)
    hashes = provenance(training_sim_config(config, fault.stage), None)
    simulator = mujoco_provenance(config.inputs.urdf)
    case = FaultCase(
        run_steps=run_steps,
        car=fault.car,
        seed=fault.seed,
        stage=fault.stage,
        level=fault.level,
        actions=fault.actions.tolist(),
        warning=fault.warning,
        time_s=fault.time_s,
        message=fault.message,
        settings_hash=settings_hash(config),
        physics_hash=str(hashes["physics_hash"]),
        controller_config_hash=str(hashes["controller_config_hash"]),
        car_model_hash=simulator["car_model_hash"],
        mujoco_version=simulator["mujoco_version"],
        git_sha=str(hashes["git_sha"]),
    )
    path = folder / f"{run_steps}-{fault.car}.json"
    write_atomically(path, json.dumps(asdict(case)))
    return path


def read_case(path: Path) -> FaultCase:
    """The case in `path`; raises ValueError if it is not a complete one."""
    try:
        case = FaultCase(**json.loads(path.read_text()))
        shape = np.array(case.actions, dtype=np.float32).shape
    except (TypeError, ValueError) as error:
        raise ValueError(f"{path} is not a saved fault: {error}") from error
    if len(shape) != 2 or shape[0] < 1 or shape[1] != len(nozzle_names()):
        raise ValueError(f"{path}: actions must be one row per control step, not {shape}")
    if case.stage not in ALL_STAGE_NAMES or type(case.seed) is not int or case.seed < 0:
        raise ValueError(f"{path}: no episode has stage {case.stage!r} and seed {case.seed!r}")
    return case

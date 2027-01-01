"""Where a training run keeps its files, and how checkpoints are saved and loaded.

    runs/<run-id>/
      latest/            model.zip, vecnormalize.pkl, state.json (resume from here)
      best/              the same, for the best eval success so far
      checkpoints/<n>/   model.zip, vecnormalize.pkl every `every_steps` steps
      config.yaml        the `--config` file of the run's first start
      configs/           the configs/*.toml the run started with
      settings.yaml      every setting the run trains with, and their hash (saved_settings.py)
      tb/                TensorBoard logs

`runs/` is gitignored and stays on the training machine (ADR-003). state.json holds
the step count, curriculum progress, best eval success (and the stages it covered), wall
time, and how many episodes ended and how many of those in a simulator fault.

A checkpoint folder is replaced whole: it is written beside itself as `<name>.partial`
and swapped in by renames, so a run killed during a save keeps a complete one
(`recover_checkpoint`).
"""

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import VecEnv, VecNormalize

from ninelives.curriculum import Curriculum
from ninelives.env import NineLivesVecEnv
from ninelives.safe_files import sync
from ninelives.sim_config import REPO_ROOT

RUNS_DIR = REPO_ROOT / "runs"
# The exported policy the game and `eval --controller ai` load (SPEC §9.12).
DEFAULT_POLICY_PATH = REPO_ROOT / "models" / "policy.json"
MODEL_FILE = "model.zip"
NORMALIZER_FILE = "vecnormalize.pkl"
STATE_FILE = "state.json"


@dataclass
class RunState:
    """What a run knows besides the network and normalizer. `steps` repeats the model's
    own count so state.json can be read without loading the model."""

    steps: int
    # The run's planned length; the learning rate decays over it.
    total_steps: int
    curriculum: Curriculum
    best_eval_success: float
    wall_seconds: float
    # The stages `best_eval_success` was measured over (the unlocked ones then).
    best_eval_stages: list[str] = field(default_factory=list)
    # Training episodes that ended, and those of them that ended in a simulator fault.
    episodes_ended: int = 0
    simulator_faults: int = 0


def record_progress(
    state: RunState, steps: int, wall_seconds_before: float, started_at: float
) -> None:
    """Sets the step count and the run's total wall time (earlier chunks plus this one)."""
    state.steps = steps
    state.wall_seconds = wall_seconds_before + time.monotonic() - started_at


def save_checkpoint(
    folder: Path, model: PPO, normalizer: VecNormalize, state: RunState | None = None
) -> None:
    """Writes the model, the normalizer statistics and (if given) the run state, as a
    new `folder` that replaces the old one."""
    recover_checkpoint(folder)
    partial, old = beside(folder, "partial"), beside(folder, "old")
    for leftover in (partial, old):
        if leftover.exists():
            shutil.rmtree(leftover)
    partial.mkdir(parents=True)
    model.save(partial / MODEL_FILE)
    normalizer.save(str(partial / NORMALIZER_FILE))
    if state is not None:
        (partial / STATE_FILE).write_text(json.dumps(state_to_dict(state), indent=2))
    for path in (*partial.iterdir(), partial):
        sync(path)
    if folder.exists():
        folder.rename(old)
    partial.rename(folder)
    sync(folder.parent)
    if old.exists():
        shutil.rmtree(old)


def beside(folder: Path, ending: str) -> Path:
    return folder.with_name(f"{folder.name}.{ending}")


def recover_checkpoint(folder: Path) -> None:
    """Puts back the checkpoint a save had moved aside when it was killed before the new
    one was in place."""
    old = beside(folder, "old")
    if old.is_dir() and not folder.exists():
        old.rename(folder)


def load_checkpoint(
    folder: Path, env: VecEnv, curriculum: Curriculum
) -> tuple[PPO, VecNormalize, RunState]:
    """The model, normalizer (wrapping `env`, still training) and state in `folder`.
    `curriculum` is built from the current config; the saved progress is applied to it."""
    recover_checkpoint(folder)
    if not (folder / STATE_FILE).is_file():
        raise FileNotFoundError(f"no checkpoint to resume in {folder}")
    normalizer = VecNormalize.load(str(folder / NORMALIZER_FILE), env)
    normalizer.training = True
    model = PPO.load(folder / MODEL_FILE, env=normalizer, device="cpu")
    saved = json.loads((folder / STATE_FILE).read_text())
    curriculum.restore(saved["curriculum"])
    state = RunState(
        steps=saved["steps"],
        total_steps=saved.get("total_steps", 0),
        curriculum=curriculum,
        best_eval_success=saved["best_eval_success"],
        best_eval_stages=saved.get("best_eval_stages", []),
        wall_seconds=saved["wall_seconds"],
        # Checkpoints saved before simulator faults were counted lack both.
        episodes_ended=saved.get("episodes_ended", 0),
        simulator_faults=saved.get("simulator_faults", 0),
    )
    return model, normalizer, state


def load_model_and_normalizer(folder: Path) -> tuple[PPO, VecNormalize]:
    """The model and normalizer statistics saved in a checkpoint folder (for export).
    SB3 needs an env to attach the statistics to; a one-env sim stands in."""
    if not (folder / MODEL_FILE).is_file():
        raise FileNotFoundError(f"no {MODEL_FILE} in {folder}")
    model = PPO.load(folder / MODEL_FILE, device="cpu")
    normalizer = VecNormalize.load(str(folder / NORMALIZER_FILE), NineLivesVecEnv(n_envs=1))
    normalizer.training = False
    return model, normalizer


def state_to_dict(state: RunState) -> dict[str, Any]:
    """state.json's contents."""
    return {
        "steps": state.steps,
        "total_steps": state.total_steps,
        "curriculum": state.curriculum.progress(),
        "best_eval_success": state.best_eval_success,
        "best_eval_stages": state.best_eval_stages,
        "wall_seconds": state.wall_seconds,
        "episodes_ended": state.episodes_ended,
        "simulator_faults": state.simulator_faults,
    }

"""Runs a trained policy on fixed seeds and collects how each episode ended.

Training uses it to keep the best checkpoint (SPEC §9.10): every episode starts from a
known seed, and the policy acts deterministically on observations normalized with the
run's VecNormalize statistics. Each result is BatchedSim's episode row (SPEC §10 fields).
An episode MuJoCo breaks is a row with `simulator_fault`, not a success and not a crash.
A residual run's policy is scored the way it trained: as PD plus its residual; a Hybrid
run's as the shipped Hybrid controller.
"""

import json
from typing import Any

import numpy as np
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import VecNormalize

from ninelives.env import batched_sim, finished_episode
from ninelives.eval import evaluate, flyable_seeds
from ninelives.export import export_policy
from ninelives.mujoco_batch import EpisodeFault
from ninelives.sim_config import SimInputs, load_sim_config
from ninelives.train_config import SCENARIO_STAGE


def checkpoint_policy_json(model: PPO, normalizer: VecNormalize) -> str:
    """The model exported as the policy JSON the game loads (export it once per checkpoint)."""
    return json.dumps(export_policy(model, normalizer, "checkpoint-eval"))


def evaluate_hybrid(
    policy_json: str,
    episodes: int,
    first_seed: int,
    mode: str,
    stage: str,
    inputs: SimInputs | None = None,
) -> list[dict[str, Any]]:
    """Scores the policy as it ships (DECISIONS 2026-10-21, D4): run by the Rust Hybrid
    controller (PD until the gate hands over), the code the game and the eval runner use.
    Each stage runs at its hardest level; rows in seed order."""
    report = evaluate(
        "hybrid", stage, mode, episodes, first_seed, policy_json=policy_json, inputs=inputs
    )
    return report["episodes"]


def evaluate_fixed_seeds(
    model: PPO,
    normalizer: VecNormalize,
    episodes: int,
    first_seed: int,
    mode: str,
    stage: str,
    level: int,
    residual: dict[str, object] | None = None,
    simulator: str = "rapier",
    inputs: SimInputs | None = None,
) -> list[dict[str, Any]]:
    """One episode per seed first_seed, first_seed + 1, …; their rows in seed order. On
    stage G a seed whose scenario is impossible has no episode and no row.
    `residual` is the run's `ResidualSettings.as_sim_json()` (None: no residual);
    `inputs` the car and texts it trains on."""
    inputs = inputs or SimInputs.read()
    config = load_sim_config(mode, stage, residual=residual, inputs=inputs)
    seeds = list(range(first_seed, first_seed + episodes))
    if stage == SCENARIO_STAGE:
        seeds = flyable_seeds(config, seeds)
        if not seeds:
            raise ValueError(
                f"every scenario from seed {first_seed} to {first_seed + episodes - 1} is "
                "impossible (obstacles.toml)"
            )
    sim = batched_sim(simulator, len(seeds), config, first_seed, None, inputs.urdf)
    sim.set_stage_and_level(stage, level)
    observations = sim.reset(np.array(seeds, dtype=np.uint64))
    rows: list[dict[str, Any] | None] = [None] * len(seeds)
    while None in rows:
        actions, _ = model.predict(normalizer.normalize_obs(observations), deterministic=True)
        observations, _, _, _, info = sim.step(actions.astype(np.float32))
        for fault in info.get("faults", []):
            if rows[fault.car] is None:
                rows[fault.car] = faulted_row(fault)
        for row in np.flatnonzero(info["done"]):
            if rows[row] is None:
                rows[row] = finished_episode(info, row)
    return rows


def faulted_row(fault: EpisodeFault) -> dict[str, Any]:
    """The row of an eval episode MuJoCo broke."""
    return {
        "seed": fault.seed,
        "stage": fault.stage,
        "level": fault.level,
        "success": False,
        "crash_cause": None,
        "simulator_fault": True,
    }


def success_and_crash_rates(rows: list[dict[str, Any]]) -> tuple[float, float]:
    """The fraction of episode rows that succeeded, and that crashed."""
    successes = sum(row["success"] for row in rows)
    crashes = sum(row["crash_cause"] is not None for row in rows)
    return successes / len(rows), crashes / len(rows)

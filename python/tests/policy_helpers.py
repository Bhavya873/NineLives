"""Shared by the export tests: a made-up SB3 policy and observations to run it on."""

import numpy as np
import torch
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import VecNormalize

from ninelives.env import NineLivesVecEnv
from ninelives_sim import obs_spec

OBS_DIM = len(obs_spec())


def random_policy() -> tuple[PPO, VecNormalize]:
    """An untrained SB3 policy with large random weights and made-up normalizer stats,
    so the parity check exercises every layer and the normalization."""
    rng = np.random.default_rng(0)
    torch.manual_seed(0)
    # One serial MKL vector call first: pytorch/pytorch#188792, fixed in torch 2.16.
    torch.sqrt(torch.ones(1))
    normalizer = VecNormalize(NineLivesVecEnv(n_envs=2), clip_obs=10.0)
    model = PPO(
        "MlpPolicy",
        normalizer,
        n_steps=64,
        policy_kwargs={
            "net_arch": {"pi": [128, 128], "vf": [128, 128]},
            "activation_fn": torch.nn.Tanh,
        },
        device="cpu",
    )
    with torch.no_grad():
        for parameter in model.policy.parameters():
            parameter.normal_(0.0, 0.3)
    size = normalizer.observation_space.shape[0]
    normalizer.obs_rms.mean = rng.normal(0.0, 2.0, size)
    normalizer.obs_rms.var = rng.uniform(0.1, 5.0, size)
    return model, normalizer


def random_observations(count: int) -> np.ndarray:
    rng = np.random.default_rng(1)
    return rng.normal(0.0, 3.0, size=(count, OBS_DIM)).astype(np.float32)

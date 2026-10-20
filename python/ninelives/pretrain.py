"""Behaviour cloning before PPO (M7, approach 3): copy the PD baseline into the policy
network, so PPO starts from PD's skill on every stage instead of from nothing.

PD runs in Rust: `BatchedSim.pd_actions()` labels each observation with the action PD
would take there (Python never re-implements PD, CLAUDE.md golden rule 1). Steps:
1. PD drives the training envs (current stage mix, domain randomization as configured);
   every (observation, PD action) and reward is kept.
2. The VecNormalize observation and return statistics are fitted on that data.
3. The policy's action mean learns PD's action (squared error; at a throttle limit only
   the side inside the limit counts, since PPO clips actions to [−1, 1] anyway). The
   value head can learn the discounted normalized returns.
4. DAgger-lite rounds: the cloned policy drives (with its small exploration noise), PD
   labels the states it reaches, and the policy trains again on everything so far.
5. The log std is set small, so PPO's exploration does not wreck the cloned behaviour.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import torch
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import VecNormalize

from ninelives.env import NineLivesVecEnv
from ninelives.train_config import PretrainSettings

# A teacher action this close to ±1 is "at the throttle limit" (0 or full throttle).
AT_LIMIT = 1e-4

# Picks the actions that drive the envs (N × 10) from raw observations (N × 41).
Driver = Callable[[np.ndarray], np.ndarray]


@dataclass
class Rollout:
    """Steps collected from N envs over T control steps, time-major (T × N × ...)."""

    observations: np.ndarray  # raw, T × N × 41
    labels: np.ndarray  # the teacher's actions, T × N × 10
    rewards: np.ndarray  # raw rewards, T × N
    dones: np.ndarray  # the episode ended on this step, T × N


def collect(env: NineLivesVecEnv, steps: int, driver: Driver | None) -> Rollout:
    """About `steps` env steps (rounded up to whole batches of envs) with PD's labels.
    `driver` picks the actions that are executed; None lets PD drive. PD is asked on
    every step, so its warm start follows each episode as in eval."""
    sim = env.sim
    count = env.num_envs
    batches = -(-steps // count)
    observations = np.zeros((batches, count, env.observation_space.shape[0]), np.float32)
    labels = np.zeros((batches, count, env.action_space.shape[0]), np.float32)
    rewards = np.zeros((batches, count), np.float32)
    dones = np.zeros((batches, count), bool)
    observation = sim.reset()
    for step in range(batches):
        label = sim.pd_actions()
        action = label if driver is None else driver(observation).astype(np.float32)
        observations[step] = observation
        labels[step] = label
        observation, rewards[step], terminated, truncated, _ = sim.step(action)
        dones[step] = terminated | truncated
    return Rollout(observations, labels, rewards, dones)


def fit_normalizer(normalizer: VecNormalize, rollout: Rollout) -> None:
    """Fits the observation statistics, and the return statistics VecNormalize scales
    rewards by (its running discounted return, reset at episode ends), on `rollout`."""
    normalizer.obs_rms.update(flatten(rollout.observations))
    running = np.zeros(rollout.rewards.shape[1])
    returns = np.zeros_like(rollout.rewards)
    for step in range(len(rollout.rewards)):
        running = running * normalizer.gamma + rollout.rewards[step]
        returns[step] = running
        running[rollout.dones[step]] = 0.0
    normalizer.ret_rms.update(returns.reshape(-1))


def discounted_returns(
    rewards: np.ndarray, dones: np.ndarray, gamma: float
) -> tuple[np.ndarray, np.ndarray]:
    """Each step's discounted return to the end of its episode (T × N), and which steps
    have one: an episode still running when the rollout stopped has no known return."""
    returns = np.zeros_like(rewards)
    known = np.zeros_like(dones)
    running = np.zeros(rewards.shape[1], dtype=rewards.dtype)
    episode_ends_later = np.zeros(rewards.shape[1], dtype=bool)
    for step in reversed(range(len(rewards))):
        running[dones[step]] = 0.0
        episode_ends_later |= dones[step]
        running = rewards[step] + gamma * running
        returns[step] = running
        known[step] = episode_ends_later
    return returns, known


def flatten(array: np.ndarray) -> np.ndarray:
    """T × N × ... → (T·N) × ..."""
    return array.reshape(-1, *array.shape[2:])


@dataclass
class Dataset:
    """Everything collected so far, flat: raw observations, labels, value targets."""

    observations: np.ndarray
    labels: np.ndarray
    returns: np.ndarray
    known: np.ndarray

    def add(self, other: "Dataset") -> "Dataset":
        """This data followed by `other`."""
        return Dataset(
            np.concatenate([self.observations, other.observations]),
            np.concatenate([self.labels, other.labels]),
            np.concatenate([self.returns, other.returns]),
            np.concatenate([self.known, other.known]),
        )


def to_dataset(rollout: Rollout, normalizer: VecNormalize) -> Dataset:
    """A rollout as flat training data; value targets are returns of normalized rewards,
    what PPO's value head predicts under VecNormalize."""
    rewards = normalizer.normalize_reward(rollout.rewards)
    returns, known = discounted_returns(rewards, rollout.dones, normalizer.gamma)
    return Dataset(
        flatten(rollout.observations),
        flatten(rollout.labels),
        returns.reshape(-1).astype(np.float32),
        known.reshape(-1),
    )


def imitation_loss(mean: torch.Tensor, labels: torch.Tensor) -> torch.Tensor:
    """Squared error of the action mean to the teacher's action. Where the teacher is at
    a throttle limit, only the error inside the limit counts: any mean at or past −1
    gives throttle 0 once clipped, exactly what PD commands."""
    error = mean - labels
    error = torch.where(labels <= -1.0 + AT_LIMIT, torch.clamp(error, min=0.0), error)
    error = torch.where(labels >= 1.0 - AT_LIMIT, torch.clamp(error, max=0.0), error)
    return (error**2).mean()


def train_on(
    model: PPO,
    normalizer: VecNormalize,
    data: Dataset,
    settings: PretrainSettings,
    optimizer: torch.optim.Optimizer,
) -> None:
    """`settings.epochs` passes over `data` in shuffled minibatches."""
    policy = model.policy
    generator = np.random.default_rng(len(data.labels))
    for epoch in range(settings.epochs):
        order = generator.permutation(len(data.labels))
        action_losses = []
        value_losses = []
        for start in range(0, len(order), settings.batch_size):
            rows = order[start : start + settings.batch_size]
            normalized = normalizer.normalize_obs(data.observations[rows])
            observations = torch.as_tensor(normalized, dtype=torch.float32)
            latent_pi, latent_vf = policy.mlp_extractor(policy.extract_features(observations))
            action_loss = imitation_loss(
                policy.action_net(latent_pi), torch.as_tensor(data.labels[rows])
            )
            loss = action_loss
            if settings.fit_value:
                value_loss = value_error(policy.value_net(latent_vf), data, rows)
                loss = loss + value_loss
                value_losses.append(value_loss.item())
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            action_losses.append(action_loss.item())
        value_text = f", value loss {np.mean(value_losses):.4f}" if value_losses else ""
        print(
            f"pretrain epoch {epoch + 1}/{settings.epochs}: "
            f"action loss {np.mean(action_losses):.5f}{value_text}",
            flush=True,
        )


def value_error(values: torch.Tensor, data: Dataset, rows: np.ndarray) -> torch.Tensor:
    """Squared error of the value head on the rows whose return is known."""
    known = torch.as_tensor(data.known[rows])
    targets = torch.as_tensor(data.returns[rows])
    errors = (values.squeeze(-1) - targets) ** 2
    return (errors * known).sum() / known.sum().clamp(min=1)


def policy_driver(model: PPO, normalizer: VecNormalize) -> Driver:
    """The policy acting with its exploration noise, as PPO will, on raw observations."""

    def drive(observations: np.ndarray) -> np.ndarray:
        actions, _ = model.predict(normalizer.normalize_obs(observations), deterministic=False)
        return actions

    return drive


def set_log_std(model: PPO, log_std: float) -> None:
    """Sets every action's exploration log std."""
    with torch.no_grad():
        model.policy.log_std.fill_(log_std)


def pretrain(
    model: PPO, normalizer: VecNormalize, env: NineLivesVecEnv, settings: PretrainSettings
) -> None:
    """Clones PD into `model`'s policy (and value head) on `env`'s current stage mix, and
    fits `normalizer`'s statistics. See the module docstring for the steps."""
    print(f"pretrain: PD drives {settings.steps} steps", flush=True)
    rollout = collect(env, settings.steps, driver=None)
    fit_normalizer(normalizer, rollout)
    data = to_dataset(rollout, normalizer)
    optimizer = torch.optim.Adam(model.policy.parameters(), lr=settings.learning_rate)
    train_on(model, normalizer, data, settings, optimizer)
    set_log_std(model, settings.log_std)
    for round_number in range(settings.dagger_rounds):
        print(
            f"pretrain: DAgger round {round_number + 1}/{settings.dagger_rounds}, "
            f"the policy drives {settings.dagger_steps} steps",
            flush=True,
        )
        rollout = collect(env, settings.dagger_steps, policy_driver(model, normalizer))
        data = data.add(to_dataset(rollout, normalizer))
        train_on(model, normalizer, data, settings, optimizer)
        set_log_std(model, settings.log_std)

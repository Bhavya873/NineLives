"""SB3's PPO rollout buffer with its minibatch row copy done in Rust, the largest Python
cost of a training round (docs/research/training-profile.md)."""

import numpy as np
from stable_baselines3.common.buffers import RolloutBuffer
from stable_baselines3.common.type_aliases import RolloutBufferSamples
from stable_baselines3.common.vec_env import VecNormalize

from ninelives_sim import take_rows


class RustRolloutBuffer(RolloutBuffer):
    """Gives the same minibatches as `RolloutBuffer`, from float32 observations and actions."""

    def _get_samples(
        self, batch_inds: np.ndarray, env: VecNormalize | None = None
    ) -> RolloutBufferSamples:
        tables = [take_rows(table, batch_inds) for table in (self.observations, self.actions)]
        # One value per row, so these flatten to one dimension.
        columns = [
            take_rows(column, batch_inds).reshape(-1)
            for column in (self.values, self.log_probs, self.advantages, self.returns)
        ]
        # take_rows returns new arrays, so the tensors can use their memory.
        return RolloutBufferSamples(
            *(self.to_torch(array, copy=False) for array in (*tables, *columns))
        )

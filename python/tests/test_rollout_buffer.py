"""The Rust row copy gives SB3's minibatches, and training uses it."""

import numpy as np
import pytest
import torch
from gymnasium import spaces
from stable_baselines3.common.buffers import RolloutBuffer

from ninelives.rollout_buffer import RustRolloutBuffer
from ninelives.sim_config import CONFIGS_DIR
from ninelives.train import make_vec_env, new_run
from ninelives.train_config import load_train_config
from ninelives_sim import take_rows

STEPS = 8
CARS = 5


def filled_buffer(buffer_class: type[RolloutBuffer]) -> RolloutBuffer:
    """A full buffer of the same random data for either class."""
    observations = spaces.Box(-1.0, 1.0, (7,), np.float32)
    actions = spaces.Box(-1.0, 1.0, (3,), np.float32)
    buffer = buffer_class(STEPS, observations, actions, device="cpu", n_envs=CARS)
    random = np.random.default_rng(1)
    for name in (
        "observations",
        "actions",
        "values",
        "log_probs",
        "advantages",
        "returns",
    ):
        array = getattr(buffer, name)
        array[:] = random.standard_normal(array.shape, dtype=np.float32)
    buffer.full = True
    return buffer


def minibatches(buffer: RolloutBuffer, batch_size: int) -> list:
    np.random.seed(2)
    return list(buffer.get(batch_size))


def test_every_minibatch_matches_stable_baselines3():
    # 40 rows in batches of 16: the last one is short.
    expected = minibatches(filled_buffer(RolloutBuffer), 16)
    actual = minibatches(filled_buffer(RustRolloutBuffer), 16)

    assert [len(batch.old_values) for batch in actual] == [16, 16, 8]
    for expected_batch, actual_batch in zip(expected, actual, strict=True):
        for name, expected_field, actual_field in zip(
            expected_batch._fields, expected_batch, actual_batch, strict=True
        ):
            assert actual_field.shape == expected_field.shape, name
            assert actual_field.dtype == expected_field.dtype, name
            assert torch.equal(actual_field, expected_field), name


def table() -> np.ndarray:
    return np.arange(12, dtype=np.float32).reshape(4, 3)


def test_take_rows_returns_the_rows_in_the_order_asked_including_repeats():
    rows = np.array([3, 0, 3, 1], dtype=np.int64)
    np.testing.assert_array_equal(take_rows(table(), rows), table()[rows])


def test_take_rows_reads_row_numbers_that_are_not_contiguous():
    rows = np.array([3, 9, 1, 9], dtype=np.int64)[::2]
    np.testing.assert_array_equal(take_rows(table(), rows), table()[rows])


def test_take_rows_of_no_rows_keeps_the_width():
    assert take_rows(table(), np.array([], dtype=np.int64)).shape == (0, 3)


@pytest.mark.parametrize("row", [-1, 4])
def test_take_rows_refuses_a_row_outside_the_table(row):
    with pytest.raises(ValueError, match=f"row {row} is outside a table of 4 rows"):
        take_rows(table(), np.array([0, row], dtype=np.int64))


@pytest.mark.parametrize("layout", [np.asfortranarray, lambda rows: rows[:, ::2]])
def test_take_rows_refuses_a_table_that_is_not_c_contiguous(layout):
    with pytest.raises(ValueError, match="C-contiguous"):
        take_rows(layout(table()), np.array([0], dtype=np.int64))


def test_a_new_training_run_uses_the_rust_buffer(tmp_path):
    config = load_train_config(CONFIGS_DIR / "train/base.yaml")
    config.ppo.n_envs = 2
    config.ppo.batch_size = 512
    config.curriculum_unlock_on_pd = False
    model, _ = new_run(config, make_vec_env(config), tmp_path)

    assert isinstance(model.rollout_buffer, RustRolloutBuffer)

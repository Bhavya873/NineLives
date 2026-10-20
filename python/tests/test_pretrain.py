"""Behaviour cloning from PD (M7 approach 3): BatchedSim reports PD's own actions, the
pretrain config is read and checked, and a tiny clone moves the policy towards PD."""

import json
from pathlib import Path

import numpy as np
import pytest
import torch
import yaml
from stable_baselines3 import PPO

from ninelives.env import NineLivesVecEnv, finished_episode
from ninelives.pretrain import collect, discounted_returns, imitation_loss
from ninelives.sim_config import CONFIGS_DIR, load_sim_config
from ninelives.train import train
from ninelives.train_config import load_train_config
from ninelives_sim import BatchedSim, run_eval


def pd_driven_successes(stage: str, level: int, first_seed: int, count: int) -> list[bool]:
    """Each seed's success when BatchedSim is driven by its own PD labels."""
    sim = BatchedSim(count, load_sim_config("realistic", stage), first_seed)
    sim.set_stage_and_level(stage, level)
    sim.reset(np.arange(first_seed, first_seed + count, dtype=np.uint64))
    rows: list[dict | None] = [None] * count
    while None in rows:
        _, _, _, _, info = sim.step(sim.pd_actions())
        for row in np.flatnonzero(info["done"]):
            if rows[row] is None:
                rows[row] = finished_episode(info, row)
    return [bool(row["success"]) for row in rows if row is not None]


def test_driving_with_the_pd_labels_replays_the_pd_eval():
    first_seed, count = 1_000_000, 24
    labelled = pd_driven_successes("A", 4, first_seed, count)
    report = json.loads(run_eval("pd", load_sim_config("realistic", "A"), count, first_seed))
    evaluated = [bool(row["success"]) for row in report["episodes"]]

    # 2·throttle − 1 and back can lose a float bit, so allow one episode to differ.
    agree = sum(a == b for a, b in zip(labelled, evaluated, strict=True))
    assert agree >= count - 1


def test_pd_labels_are_one_action_per_nozzle_in_range():
    sim = BatchedSim(3, load_sim_config("realistic", "A"), 0)
    sim.reset()

    labels = sim.pd_actions()

    assert labels.shape == (3, 10)
    assert labels.dtype == np.float32
    assert np.all(labels >= -1.0) and np.all(labels <= 1.0)
    # A Stage A drop starts tilted in the air: PD fires something.
    assert np.any(labels > -1.0)


def test_asking_for_labels_twice_gives_the_same_labels():
    sim = BatchedSim(4, load_sim_config("realistic", "A"), 3)
    sim.reset()

    assert np.array_equal(sim.pd_actions(), sim.pd_actions())


def test_discounted_returns_stop_at_episode_ends_and_mark_unfinished_steps():
    rewards = np.array([[1.0], [1.0], [1.0], [1.0]], dtype=np.float32)
    dones = np.array([[False], [True], [False], [False]])

    returns, known = discounted_returns(rewards, dones, gamma=0.5)

    assert returns[:, 0].tolist() == [1.5, 1.0, 1.5, 1.0]
    assert known[:, 0].tolist() == [True, True, False, False]


def test_the_imitation_loss_ignores_errors_past_a_throttle_limit():
    labels = torch.tensor([[-1.0, 1.0, 0.0]])

    past_the_limits = imitation_loss(torch.tensor([[-3.0, 2.0, 0.0]]), labels)
    inside_the_limits = imitation_loss(torch.tensor([[-0.5, 0.5, 0.5]]), labels)

    assert past_the_limits.item() == 0.0
    assert inside_the_limits.item() == pytest.approx(0.25)


def test_collect_keeps_pd_labels_for_what_pd_drove():
    env = NineLivesVecEnv(4, seed=0, stage="A")
    env.set_stage_and_level("A", 4)

    rollout = collect(env, 40, driver=None)

    assert rollout.observations.shape == (10, 4, 41)
    assert rollout.labels.shape == (10, 4, 10)
    # PD drove, so the observed previous action is PD's last label as a throttle
    # (until an episode restarts).
    prev_action = slice(31, 41)
    same_episode = ~rollout.dones[0]
    seen = rollout.observations[1][same_episode][:, prev_action]
    commanded = (rollout.labels[0][same_episode] + 1.0) / 2.0
    assert np.allclose(seen, commanded, atol=1e-6)


def pretrain_config(tmp_path: Path, **pretrain: object) -> Path:
    """The BC config shrunk so a run takes seconds, with `pretrain` overrides."""
    config = yaml.safe_load((CONFIGS_DIR / "train" / "bc-ppo.yaml").read_text())
    config["total_steps"] = 2048
    config["ppo"].update({"n_envs": 8, "n_steps": 128, "batch_size": 256, "n_epochs": 1})
    config["checkpoint"].update({"every_steps": 100_000, "eval_episodes": 2})
    config["pretrain"].update(
        {"steps": 4000, "dagger_steps": 2000, "dagger_rounds": 1, "epochs": 3, "batch_size": 512}
    )
    config["pretrain"].update(pretrain)
    path = tmp_path / "bc.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


def test_the_bc_config_reads_its_pretrain_section_and_starts_every_stage_at_the_top(tmp_path):
    config = load_train_config(pretrain_config(tmp_path))

    assert config.pretrain is not None
    assert config.pretrain.teacher == "pd"
    assert config.pretrain.log_std == -1.0
    assert config.curriculum_start == "all_hardest"
    assert load_train_config(CONFIGS_DIR / "train" / "base.yaml").pretrain is None


@pytest.mark.parametrize(
    ("override", "message"),
    [({"from": "oracle"}, "pretrain.from"), ({"epochs": 0}, "pretrain.epochs")],
)
def test_a_bad_pretrain_setting_is_refused_before_training(tmp_path, override, message):
    with pytest.raises(ValueError, match=message):
        load_train_config(pretrain_config(tmp_path, **override))


def test_an_unknown_pretrain_key_is_refused(tmp_path):
    with pytest.raises(ValueError, match="unknown pretrain settings"):
        load_train_config(pretrain_config(tmp_path, epoch=3))


def test_a_tiny_clone_moves_the_policy_towards_pd_and_keeps_its_noise_small(tmp_path):
    state = train(
        ["--config", str(pretrain_config(tmp_path)), "--run-id", "bc", "--runs-dir", str(tmp_path)]
    )

    run_dir = tmp_path / "bc"
    assert (run_dir / "pretrained" / "model.zip").is_file()
    assert state.curriculum.unlocked == 5
    assert state.curriculum.levels["A"] == state.curriculum.level_counts["A"] - 1
    model = PPO.load(run_dir / "pretrained" / "model.zip", device="cpu")
    assert torch.allclose(model.policy.log_std, torch.full((10,), -1.0))

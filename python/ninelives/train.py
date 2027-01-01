"""PPO training (SPEC §9.9, §9.10; PLAN §5.3).

    python -m ninelives.train --config configs/train/base.yaml --run-id <name>
    python -m ninelives.train --config configs/train/base.yaml --run-id <name> --resume
    python -m ninelives.train --config configs/train/example.yaml --run-id <name> \
        --set ppo.gamma=0.995          # change settings, as often as needed
    python -m ninelives.train --config runs/<name>/settings.yaml --run-id <again>
    ... --max-minutes 60   # save and stop after an hour of wall time
    ... --mlflow [DIR]     # also track the run in a local MLflow store (run_tracking.py)

A config with `play_moments` starts a share of its episodes from shared play moments; the
run records that file's hash and count in runs/<name>/play_moments.jsonl, as does a run
warm-started from one that did. `ninelives.promote` then requires the `play` eval cell.
A `--config` may name every value, be made of parts, or be a run's saved settings
(docs/training-setup.md). Everything lands in runs/<name>/ (see run_files.py). A run
always saves `latest/` when it stops, even on Ctrl-C, so `--resume` loses at most the
last rollout. A car MuJoCo breaks ends its own episode only; its case goes to
`runs/<name>/faults/`, and too many of them stop the run (`max_fault_share`).
"""

import argparse
import contextlib
import json
import logging
import pickle
import shutil
from pathlib import Path

import torch
import yaml
from stable_baselines3 import PPO
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.utils import LinearSchedule
from stable_baselines3.common.vec_env import VecNormalize

from ninelives.callbacks import (
    CurriculumCallback,
    FiniteCheckCallback,
    RunCheckpointCallback,
    SimulatorFaultCallback,
    TimeLimitCallback,
    controller_json,
    residual_json,
)
from ninelives.curriculum import Curriculum
from ninelives.env import NineLivesVecEnv
from ninelives.eval import evaluate
from ninelives.mlflow_store import DEFAULT_STORE_DIR, load_mlflow_module
from ninelives.play_moments import (
    MomentFile,
    as_jsonl,
    read_moments,
    record_training_start,
)
from ninelives.rollout_buffer import RustRolloutBuffer
from ninelives.run_files import (
    RUNS_DIR,
    RunState,
    load_checkpoint,
    recover_checkpoint,
    save_checkpoint,
)
from ninelives.saved_settings import (
    SETTINGS_FILE,
    StartRecord,
    copy_toml_configs,
    differing_settings,
    read_saved,
    saved_text,
    start_record,
)
from ninelives.setup_loader import Setup, load_setup
from ninelives.setup_values import check_range
from ninelives.train_config import TrainConfig, check_scenario_stage

log = logging.getLogger(__name__)

# Activation names a training YAML may use, and the torch layer each one means.
ACTIVATIONS = {"tanh": torch.nn.Tanh, "relu": torch.nn.ReLU}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """The command line (`argv`, or the real one when None)."""
    parser = argparse.ArgumentParser(description="Train the Nine Lives policy with PPO.")
    parser.add_argument("--config", type=Path, required=True, help="training YAML")
    parser.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="PART.KEY=VALUE",
        help="change one setting (repeatable)",
    )
    parser.add_argument("--run-id", required=True, help="folder name under runs/")
    parser.add_argument("--resume", action="store_true", help="continue runs/<id>/latest")
    parser.add_argument("--max-minutes", type=float, default=None, help="stop after this")
    parser.add_argument(
        "--total-steps", type=int, default=None, help="override the config's total_steps"
    )
    parser.add_argument(
        "--init-from",
        type=Path,
        default=None,
        help="checkpoint folder (e.g. runs/stage-a-004/best) whose policy a new run starts from",
    )
    parser.add_argument(
        "--keep-curriculum",
        action="store_true",
        help="with --init-from: also carry over that checkpoint's unlocked stages and levels",
    )
    parser.add_argument(
        "--mlflow",
        type=Path,
        nargs="?",
        const=DEFAULT_STORE_DIR,
        default=None,
        metavar="DIR",
        help="track the run in a local MLflow store in DIR (default: mlruns/ in the repo)",
    )
    parser.add_argument("--runs-dir", type=Path, default=RUNS_DIR, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def fresh_curriculum(config: TrainConfig, env: NineLivesVecEnv) -> Curriculum:
    """The run's first stage unlocked at level 0, with the level counts the sim reports;
    with `curriculum.start_at_hardest`, every stage unlocked at its hardest level."""
    curriculum = Curriculum(
        stages=config.stages,
        weights=config.stage_weights,
        level_counts={stage: env.sim.level_count(stage) for stage in config.stages},
        window=config.curriculum_window,
        advance_at=config.curriculum_advance_at,
        unlock_every_steps=config.curriculum_unlock_every_steps,
    )
    if config.curriculum_start_at_hardest:
        curriculum.unlocked = len(config.stages)
        for stage in config.stages:
            curriculum.levels[stage] = curriculum.level_counts[stage] - 1
    return curriculum


def pd_baseline(config: TrainConfig) -> dict[str, float]:
    """PD's success per stage at full difficulty on the validation seeds: the bar the
    newest stage must match to unlock the next (`curriculum.unlock.beat_pd`)."""
    rates = {}
    for stage in config.stages:
        report = evaluate(
            "pd",
            stage,
            config.mode,
            config.eval_episodes,
            config.eval_seed,
            simulator=config.simulator,
            inputs=config.inputs,
        )
        rates[stage] = float(report["summary"]["success_rate"])
    log.info(f"PD baseline on the validation seeds: {rates}")
    return rates


def warm_start(model: PPO, normalizer: VecNormalize, checkpoint: Path) -> None:
    """Starts `model` from the policy in `checkpoint` (same network shape) and its
    observation statistics, which the policy was trained to read. Reward statistics
    stay fresh, since the reward may have changed since that run."""
    old = PPO.load(checkpoint / "model.zip", device="cpu")
    model.policy.load_state_dict(old.policy.state_dict())
    with (checkpoint / "vecnormalize.pkl").open("rb") as file:
        normalizer.obs_rms = pickle.load(file).obs_rms
    log.info(f"warm start from {checkpoint}")


def start_with_action_bias(model: PPO, action_bias: float) -> None:
    """Sets a fresh policy's action-mean bias. At −1 (SB3 clips actions to [−1, 1], and
    the sim maps −1 to throttle 0) the deterministic policy starts idling at zero
    throttle, as the quiet-throttle success rule (SPEC §9.5) needs, rather than at half
    throttle on every nozzle; sampled actions still fire about half the time, so firing
    gets explored (docs/EXPERIMENTS.md, m7-full runs)."""
    with torch.no_grad():
        model.policy.action_net.bias.fill_(action_bias)


def start_at_zero_action(model: PPO) -> None:
    """Zeroes a fresh policy's action head (weights and bias), so every action mean is
    exactly 0 whatever the observation: a residual run starts as pure PD. Gradients still
    reach the zeroed weights, so the head learns from the first update."""
    with torch.no_grad():
        model.policy.action_net.weight.zero_()
        model.policy.action_net.bias.zero_()


def new_run(
    config: TrainConfig,
    env: NineLivesVecEnv,
    run_dir: Path,
    init_from: Path | None = None,
    keep_curriculum: bool = False,
) -> tuple[PPO, RunState]:
    """A new PPO model (SPEC §9.10), fresh or warm-started from `init_from`, and run state
    at curriculum level 0."""
    normalizer = VecNormalize(env, norm_obs=True, norm_reward=True, clip_obs=config.clip_obs)
    ppo = config.ppo
    model = PPO(
        "MlpPolicy",
        normalizer,
        n_steps=ppo.n_steps,
        batch_size=ppo.batch_size,
        n_epochs=ppo.n_epochs,
        # Linear decay to 0 over the run (SB3 measures progress against total_steps,
        # also across a resume).
        learning_rate=LinearSchedule(ppo.learning_rate, 0.0, 1.0),
        gamma=ppo.gamma,
        gae_lambda=ppo.gae_lambda,
        clip_range=ppo.clip_range,
        ent_coef=ppo.ent_coef,
        policy_kwargs={
            "net_arch": {"pi": ppo.net_arch, "vf": ppo.net_arch},
            "activation_fn": ACTIVATIONS[ppo.activation],
            "log_std_init": ppo.log_std_init,
        },
        tensorboard_log=str(run_dir / "tb"),
        seed=config.seed,
        device="cpu",
        rollout_buffer_class=RustRolloutBuffer,
    )
    if init_from is None and config.residual is not None:
        start_at_zero_action(model)
    elif init_from is None:
        start_with_action_bias(model, ppo.initial_action_bias)
    else:
        warm_start(model, normalizer, init_from)
    curriculum = fresh_curriculum(config, env)
    if init_from is not None and keep_curriculum:
        saved = json.loads((init_from / "state.json").read_text())["curriculum"]
        curriculum.restore(saved)
        curriculum.last_unlock_step = 0
        env.env_method("set_stage_mix", curriculum.mix())
        log.info(f"curriculum carried over from {init_from}: {curriculum.mix()}")
    if config.curriculum_promote_on == "eval" and config.curriculum_unlock_on_pd:
        curriculum.pd_success = pd_baseline(config)
    state = RunState(
        steps=0,
        total_steps=config.total_steps,
        curriculum=curriculum,
        best_eval_success=-1.0,
        wall_seconds=0.0,
    )
    record_training_start(run_dir, state.steps, env.play_record, init_from)
    return model, state


def resume_run(config: TrainConfig, env: NineLivesVecEnv, run_dir: Path) -> tuple[PPO, RunState]:
    """The model and state saved in runs/<id>/latest, with fresh seeds so the resumed
    run does not replay the episodes it has already seen."""
    model, _, state = load_checkpoint(run_dir / "latest", env, fresh_curriculum(config, env))
    model.set_random_seed(config.seed + state.steps)
    if state.total_steps and state.total_steps != config.total_steps:
        log.warning(
            f"this run was planned for {state.total_steps} steps, the config now says "
            f"{config.total_steps}; the learning rate schedule will jump"
        )
    state.total_steps = config.total_steps
    record_training_start(run_dir, state.steps, env.play_record, None)
    return model, state


def load_config_for_run(args: argparse.Namespace) -> TrainConfig:
    """Loads the setup with its `--set` changes, applies the --total-steps override, takes
    over what saved settings started from and rejects flag combinations that do not work
    together."""
    setup = load_setup(args.config, args.set)
    apply_saved_start(args, setup)
    config = setup.config
    if args.total_steps is not None:
        check_range("run.total_steps", args.total_steps)
        config.total_steps = args.total_steps
        # More steps mean more checkpoints, so more eval seeds.
        check_scenario_stage(args.config, config)
    if args.keep_curriculum and config.controller == "hybrid":
        raise SystemExit(
            "--keep-curriculum cannot be used with controller: hybrid (it trains every stage "
            "at its hardest level, the levels its checkpoints are scored on)"
        )
    return config


def apply_saved_start(args: argparse.Namespace, setup: Setup) -> None:
    """A run started again from saved settings starts from the same checkpoint."""
    if setup.start is None or setup.start.init_from is None:
        return
    if args.init_from is not None or args.keep_curriculum:
        raise ValueError(
            f"{args.config} already says which checkpoint to start from; leave out "
            "--init-from and --keep-curriculum"
        )
    args.init_from = Path(setup.start.init_from)
    args.keep_curriculum = setup.start.keep_curriculum


def load_play_moments(config: TrainConfig) -> MomentFile | None:
    """The config's moments file (None without one); exits if it cannot be trained from."""
    if config.play_moments is None:
        return None
    try:
        moments = read_moments(config.play_moments.path())
    except (OSError, ValueError) as error:
        raise SystemExit(str(error)) from error
    if not moments.training():
        raise SystemExit(
            f"{moments.path} has no moment to train on (of {len(moments.moments)}, all held out)"
        )
    return moments


def make_vec_env(config: TrainConfig, moments: MomentFile | None = None) -> NineLivesVecEnv:
    """The batched training environment, starting on the first stage of the config.
    `moments` is the already read `play_moments` file; without it, it is read here."""
    moments = moments or load_play_moments(config)
    play = None
    if moments is not None and config.play_moments is not None:
        play = (as_jsonl(moments.training()), config.play_moments.share)
        log.info(
            f"play moments: training on {len(moments.training())} of "
            f"{len(moments.moments)}, {len(moments.held_out())} held out"
        )
    env = NineLivesVecEnv(
        config.ppo.n_envs,
        config.seed,
        config.mode,
        config.stages[0],
        config.randomize,
        config.reward_overrides,
        residual_json(config),
        config.randomize_mode,
        controller_json(config),
        randomize_share=config.randomize_share,
        survival_bonus=config.survival_bonus,
        play_moments=play,
        simulator=config.simulator,
        inputs=config.inputs,
    )
    env.play_record = None if play is None else moments.record()
    return env


def start_model(
    args: argparse.Namespace,
    config: TrainConfig,
    env: NineLivesVecEnv,
    run_dir: Path,
    start: StartRecord | None,
) -> tuple[PPO, RunState]:
    """Resumes the run in `run_dir`, or creates the run folder and a new model. `start`
    is what a new run starts from (None on a resume)."""
    if start is None:
        warn_of_changed_settings(config, run_dir)
        return resume_run(config, env, run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(args.config, run_dir / "config.yaml")
    # The TOML configs too: the reward and scenarios are part of what was trained.
    copy_toml_configs(run_dir / "configs")
    (run_dir / SETTINGS_FILE).write_text(saved_text(config, start))
    return new_run(config, env, run_dir, args.init_from, args.keep_curriculum)


def warn_of_changed_settings(config: TrainConfig, run_dir: Path) -> None:
    """A resume may run on other settings than the run started with; say which. The
    saved file keeps the first start's."""
    path = run_dir / SETTINGS_FILE
    if not path.is_file():
        return
    try:
        saved, _ = read_saved(path, yaml.safe_load(path.read_text()))
    except (OSError, ValueError, yaml.YAMLError) as error:
        log.warning(f"cannot compare with the run's saved settings: {error}")
        return
    changed = differing_settings(saved, config)
    if changed:
        log.warning(f"these differ from what the run started with: {', '.join(changed)}")


def learn_and_save(
    args: argparse.Namespace,
    config: TrainConfig,
    model: PPO,
    state: RunState,
    run_dir: Path,
    extra_callbacks: list[BaseCallback],
) -> None:
    """Runs model.learn() with the training callbacks, then saves the latest checkpoint."""
    checkpoints = RunCheckpointCallback(state, run_dir, config)
    promote_from_training = config.curriculum_promote_on == "training"
    # The finite check comes first, so a NaN step never reaches a checkpoint save.
    callbacks = [
        FiniteCheckCallback(),
        SimulatorFaultCallback(state, run_dir, config),
        CurriculumCallback(state, promote_from_training),
        checkpoints,
        TimeLimitCallback(args.max_minutes),
        *extra_callbacks,
    ]
    try:
        model.learn(
            total_timesteps=max(config.total_steps - state.steps, 0),
            callback=callbacks,
            reset_num_timesteps=not args.resume,
            tb_log_name="ppo",
        )
    except KeyboardInterrupt:
        log.info("stopped by Ctrl-C")
    # Saved on a normal end, the time limit or Ctrl-C, but not after an error or too many
    # simulator faults: a diverged model must not overwrite the last good latest/.
    checkpoints.record_progress(model.num_timesteps)
    normalizer = model.get_vec_normalize_env()
    if normalizer is not None:
        save_checkpoint(run_dir / "latest", model, normalizer, state)
    log.info(f"saved {run_dir / 'latest'} at {state.steps} steps")


def train(argv: list[str] | None = None) -> RunState:
    """Runs (or resumes) training until total_steps or the time limit; returns the state."""
    args = parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    config = load_config_for_run(args)
    run_dir = args.runs_dir / args.run_id
    recover_checkpoint(run_dir / "latest")
    recover_checkpoint(run_dir / "best")
    if not args.resume and (run_dir / "latest").exists():
        raise SystemExit(f"{run_dir} already has a run; pass --resume or pick a new --run-id")
    moments = load_play_moments(config)
    start = None
    if not args.resume:
        start = start_record(config, args.init_from, args.keep_curriculum)
    tracking = contextlib.nullcontext()
    if args.mlflow is not None:
        tracking = load_mlflow_module("run_tracking").RunTracker(args, config, run_dir, moments)
    with tracking as tracker:
        env = make_vec_env(config, moments)
        model, state = start_model(args, config, env, run_dir, start)
        # Before learn(): it resets every env, and those first episodes must already run
        # the curriculum's stages and levels.
        env.set_stage_mix(state.curriculum.mix())
        extra_callbacks = []
        if tracker is not None:
            tracker.model_ready(state)
            extra_callbacks = tracker.callbacks()
        learn_and_save(args, config, model, state, run_dir, extra_callbacks)
        if tracker is not None:
            tracker.save_results()
    return state


if __name__ == "__main__":
    train()

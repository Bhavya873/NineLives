"""Training run settings, read from `configs/train/*.yaml` (SPEC §9.10)."""

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ninelives.sim_config import REPO_ROOT, SIMULATORS, OutsideForces, SimInputs

# Activation names `ppo.activation` may use (train.py maps them to torch layers).
ACTIVATION_NAMES = ("tanh", "relu")
# The drawn stages every simulator runs (SPEC §9.6).
STAGE_NAMES = ("A", "B", "C", "D", "E", "F")
# Stage G flies the scenarios of configs/obstacles.toml, on MuJoCo only.
SCENARIO_STAGE = "G"
ALL_STAGE_NAMES = (*STAGE_NAMES, SCENARIO_STAGE)
# The seeds stage G is scored on (crates/nl-rules/src/scenario.rs); higher ones are the exam's.
VALIDATION_SEEDS = range(20_000_000, 30_000_000)
# Stages that regularly tip the car past the Hybrid gate's angle (DECISIONS 2026-10-21).
UPSETTING_STAGES = ("A", "E", "F")


# The final eval (results/) uses seeds 0–999; training's validation seeds must stay above.
TEST_SEED_COUNT = 1000
# The most cars one run trains at once.
MAX_CARS = 4096
# `max_fault_share` of a config that does not name it: 1 episode in 1,000.
DEFAULT_MAX_FAULT_SHARE = 0.001


@dataclass
class PpoSettings:
    """SB3 PPO hyperparameters."""

    n_envs: int
    n_steps: int
    batch_size: int
    n_epochs: int
    learning_rate: float
    gamma: float
    gae_lambda: float
    clip_range: float
    ent_coef: float
    net_arch: list[int]
    activation: str
    # Starting spread of the policy's action noise (SB3 `log_std_init`; 0 means std 1).
    log_std_init: float
    # Starting bias of the policy's action mean; −1 or below starts every throttle at 0.
    initial_action_bias: float


@dataclass
class ResidualSettings:
    """Residual control (M7 approach 2): each throttle is the base controller's plus
    `scale` × the policy's action, clamped to [0, 1], all in Rust."""

    # The controller the policy nudges; only "pd".
    base: str
    # Throttle per unit of action: an action in [−1, 1] moves a throttle by up to ±scale.
    scale: float
    # Divide each nudge by the mode's thrust scale, as PD's allocation does (round 6).
    force_scaled: bool = False
    # An 11th action gates every nudge by (a + 1) / 2 (round 6).
    gated: bool = False

    def as_sim_json(self) -> dict[str, object]:
        """The `residual` entry of the sim config JSON (crates/nl-py/src/config.rs)."""
        return {
            "base": self.base,
            "scale": self.scale,
            "force_scaled": self.force_scaled,
            "gated": self.gated,
        }


@dataclass
class PlayMomentsSettings:
    """Starting some training episodes from shared play moments (SPEC §9.14)."""

    # The JSON Lines file of moments; a relative path is from the repo root.
    file: str
    # The share of episodes that start from one of its training moments (above 0, up to 1).
    share: float

    def path(self) -> Path:
        """`file` as a full path."""
        return REPO_ROOT / self.file


@dataclass
class TrainConfig:
    """One training run's settings."""

    seed: int
    mode: str
    # Unlock order (SPEC §9.9); training starts with the first.
    stages: list[str]
    # How often each unlocked stage comes up.
    stage_weights: dict[str, float]
    randomize: bool
    # False keeps `mode`'s preset under randomization: a policy for one mode (round 7).
    randomize_mode: bool
    # With randomize, the share of episodes randomized; the rest run plain (R4).
    randomize_share: float
    total_steps: int
    ppo: PpoSettings
    clip_obs: float
    curriculum_window: int
    # Bar to move up a level: one value, or one per level (the last repeats).
    curriculum_advance_at: float | list[float]
    # Eval mode: unlock the next stage once the newest one matches PD at its hardest level.
    curriculum_unlock_on_pd: bool
    # Eval mode: also unlock the next stage after this many steps without one (None: never).
    curriculum_unlock_every_steps: int | None
    # Reward weights replaced for this run, e.g. {"hard_landing": 0.0} for an ablation.
    reward_overrides: dict[str, float]
    # What promotes a stage: "eval" (a deterministic fixed-seed eval at each checkpoint)
    # or "training" (the window of training episodes, which include exploration noise).
    curriculum_promote_on: str
    checkpoint_every_steps: int
    eval_episodes: int
    eval_seed: int
    # Residual control around PD; None trains the policy's action as the throttle.
    residual: ResidualSettings | None = None
    # Start with every stage unlocked at its hardest level (no curriculum to climb).
    curriculum_start_at_hardest: bool = False
    # "ai": the policy flies every step. "hybrid": train under the game's Hybrid gate (PD
    # flies until the gate hands over; each AI stretch is an episode), and score
    # checkpoints as the shipped Hybrid controller.
    controller: str = "ai"
    # Extra reward per step while upright. Only the hover-hack experiment (SPEC §9.11) sets it.
    survival_bonus: float = 0.0
    # Shared play moments some episodes start from; None trains without them.
    play_moments: PlayMomentsSettings | None = None
    # The physics the cars train and are scored on: "rapier" (the game's) or "mujoco".
    simulator: str = "rapier"
    # Training stops once more than this share of its episodes ended in a simulator fault
    # (MuJoCo broke the car). The first fault never stops it.
    max_fault_share: float = DEFAULT_MAX_FAULT_SHARE
    # The car and simulator texts the run flies; not a YAML key.
    inputs: SimInputs = field(default_factory=SimInputs.read)


# Where each TrainConfig field sits in a training YAML.
YAML_PATHS = {
    "seed": "seed",
    "mode": "mode",
    "stages": "stages",
    "stage_weights": "curriculum.stage_weights",
    "randomize": "randomize",
    "randomize_mode": "randomize_mode",
    "randomize_share": "randomize_share",
    "total_steps": "total_steps",
    "ppo": "ppo",
    "clip_obs": "normalize.clip_obs",
    "curriculum_window": "curriculum.window",
    "curriculum_advance_at": "curriculum.advance_at",
    "curriculum_unlock_on_pd": "curriculum.unlock.beat_pd",
    "curriculum_unlock_every_steps": "curriculum.unlock.every_steps",
    "curriculum_promote_on": "curriculum.promote_on",
    "curriculum_start_at_hardest": "curriculum.start_at_hardest",
    "reward_overrides": "reward_overrides",
    "checkpoint_every_steps": "checkpoint.every_steps",
    "eval_episodes": "checkpoint.eval_episodes",
    "eval_seed": "checkpoint.eval_seed",
    "residual": "residual",
    "controller": "controller",
    "survival_bonus": "survival_bonus",
    "play_moments": "play_moments",
    "simulator": "simulator",
    "max_fault_share": "max_fault_share",
}
# The fields `train_values` splits into one value per key. reward_overrides stays whole:
# its `shape.<name>` keys hold dots.
SPLIT_FIELDS = ("ppo", "stage_weights")


def config_fields(config: TrainConfig) -> dict[str, Any]:
    """The settings a YAML can give, by field name (without the simulator texts)."""
    values = asdict(config)
    del values["inputs"]
    return values


def train_values(config: TrainConfig) -> dict[str, Any]:
    """Every YAML setting of `config` by dotted path, defaults included."""
    values: dict[str, Any] = {}
    for name, value in config_fields(config).items():
        path = YAML_PATHS[name]
        if name in SPLIT_FIELDS:
            values.update({f"{path}.{key}": item for key, item in value.items()})
        else:
            values[path] = value
    return values


def nested(values: dict[str, Any]) -> dict[str, Any]:
    """The YAML mapping that holds `values`, the opposite of `train_values`."""
    raw: dict[str, Any] = {}
    for path, value in values.items():
        *sections, key = path.split(".")
        section = raw
        for name in sections:
            section = section.setdefault(name, {})
        section[key] = value
    return raw


def read_curriculum_settings(raw: dict[str, Any]) -> dict[str, Any]:
    """The TrainConfig fields that come from the `curriculum` section, keyed by field name."""
    curriculum = raw["curriculum"]
    unlock = curriculum.get("unlock", {})
    return {
        "stage_weights": {
            str(stage): float(weight) for stage, weight in curriculum["stage_weights"].items()
        },
        "curriculum_window": int(curriculum["window"]),
        "curriculum_advance_at": read_bar(curriculum["advance_at"]),
        "curriculum_unlock_on_pd": strict_bool(
            "curriculum.unlock.beat_pd", unlock.get("beat_pd", False)
        ),
        "curriculum_unlock_every_steps": optional_int(unlock.get("every_steps")),
        "curriculum_promote_on": str(curriculum.get("promote_on", "eval")),
        "curriculum_start_at_hardest": strict_bool(
            "curriculum.start_at_hardest", curriculum.get("start_at_hardest", False)
        ),
    }


def load_train_config(path: Path) -> TrainConfig:
    """Reads a training YAML of any kind: one that names every value, a setup made of
    parts or a run's saved settings (docs/training-setup.md)."""
    # setup_loader builds on this module, so it is imported when first needed.
    from ninelives.setup_loader import load_setup

    return load_setup(path).config


def read_train_config(
    raw: dict[str, Any], path: Path, inputs: SimInputs | None = None
) -> TrainConfig:
    """The settings of `raw`, a YAML that names every value, read from `path`; a missing
    key (or an unknown key under `ppo`) raises an error naming it."""
    try:
        config = TrainConfig(
            inputs=inputs or SimInputs.read(),
            seed=int(raw["seed"]),
            mode=str(raw["mode"]),
            stages=[str(stage) for stage in raw["stages"]],
            randomize=strict_bool("randomize", raw["randomize"]),
            randomize_mode=strict_bool("randomize_mode", raw.get("randomize_mode", True)),
            randomize_share=share_of_episodes(raw.get("randomize_share", 1.0)),
            total_steps=int(raw["total_steps"]),
            ppo=read_ppo(raw["ppo"]),
            clip_obs=float(raw["normalize"]["clip_obs"]),
            reward_overrides={
                str(name): float(value) for name, value in raw.get("reward_overrides", {}).items()
            },
            checkpoint_every_steps=int(raw["checkpoint"]["every_steps"]),
            eval_episodes=int(raw["checkpoint"]["eval_episodes"]),
            eval_seed=int(raw["checkpoint"]["eval_seed"]),
            residual=read_residual(raw.get("residual")),
            controller=str(raw.get("controller", "ai")),
            survival_bonus=float(raw.get("survival_bonus", 0.0)),
            play_moments=read_play_settings(raw.get("play_moments")),
            simulator=str(raw.get("simulator", "rapier")),
            max_fault_share=float(raw.get("max_fault_share", DEFAULT_MAX_FAULT_SHARE)),
            **read_curriculum_settings(raw),
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{path}: missing or invalid setting: {error}") from error
    check_ranges(path, config)
    return config


def read_residual(raw: dict[str, Any] | None) -> ResidualSettings | None:
    """The optional `residual` section: `{base: pd, scale: 0.5}`, optionally with
    `force_scaled` and `gated` (both default false)."""
    if raw is None:
        return None
    unknown = set(raw) - set(ResidualSettings.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown residual settings {sorted(unknown)}")
    return ResidualSettings(
        base=str(raw["base"]),
        scale=float(raw["scale"]),
        force_scaled=strict_bool("residual.force_scaled", raw.get("force_scaled", False)),
        gated=strict_bool("residual.gated", raw.get("gated", False)),
    )


def read_play_settings(raw: dict[str, Any] | None) -> PlayMomentsSettings | None:
    """The optional `play_moments` section: `{file: data/play_moments.jsonl, share: 0.1}`."""
    if raw is None:
        return None
    unknown = set(raw) - set(PlayMomentsSettings.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown play_moments settings {sorted(unknown)}")
    return PlayMomentsSettings(file=str(raw["file"]), share=float(raw["share"]))


def read_bar(value: object) -> float | list[float]:
    """`curriculum.advance_at`: one number, or a list of one number per level."""
    if isinstance(value, list):
        return [float(item) for item in value]
    return float(value)  # type: ignore[arg-type]


def optional_int(value: object) -> int | None:
    """An integer setting that may be left out (None)."""
    return None if value is None else int(value)  # type: ignore[call-overload]


def strict_bool(name: str, value: object) -> bool:
    """`value` if it is true or false; a quoted "false" must not quietly mean True."""
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false, not {value!r}")
    return value


def read_ppo(raw: dict[str, Any]) -> PpoSettings:
    """The `ppo` section with every number converted (YAML reads `3e-4` as text)."""
    unknown = set(raw) - set(PpoSettings.__dataclass_fields__)
    if unknown:
        raise ValueError(f"unknown ppo settings {sorted(unknown)}")
    return PpoSettings(
        n_envs=int(raw["n_envs"]),
        n_steps=int(raw["n_steps"]),
        batch_size=int(raw["batch_size"]),
        n_epochs=int(raw["n_epochs"]),
        learning_rate=float(raw["learning_rate"]),
        gamma=float(raw["gamma"]),
        gae_lambda=float(raw["gae_lambda"]),
        clip_range=float(raw["clip_range"]),
        ent_coef=float(raw["ent_coef"]),
        net_arch=[int(width) for width in raw["net_arch"]],
        activation=str(raw["activation"]),
        # Older run configs lack these; SB3's own defaults keep their behaviour.
        log_std_init=float(raw.get("log_std_init", 0.0)),
        initial_action_bias=float(raw.get("initial_action_bias", 0.0)),
    )


def check_ranges(path: Path, config: TrainConfig) -> None:
    """Settings that would only fail later, deep inside a run, fail here instead."""
    if config.ppo.activation not in ACTIVATION_NAMES:
        raise ValueError(f"{path}: ppo.activation must be one of {ACTIVATION_NAMES}")
    check_stages(path, config)
    if config.eval_seed < TEST_SEED_COUNT:
        raise ValueError(
            f"{path}: checkpoint.eval_seed must be at least {TEST_SEED_COUNT}: seeds "
            f"0–{TEST_SEED_COUNT - 1} are the test seeds of the final eval, never used to "
            "choose checkpoints or promote stages"
        )
    check_residual(path, config)
    check_controller(path, config)
    check_play_moments(path, config)
    check_simulator(path, config)
    if not 0.0 <= config.max_fault_share <= 1.0:
        raise ValueError(
            f"{path}: max_fault_share must be between 0 and 1, not {config.max_fault_share}"
        )
    check_scenario_stage(path, config)
    if config.curriculum_promote_on not in ("eval", "training"):
        raise ValueError(f'{path}: curriculum.promote_on must be "eval" or "training"')
    counts = {
        "ppo.n_envs": config.ppo.n_envs,
        "curriculum.window": config.curriculum_window,
        "checkpoint.every_steps": config.checkpoint_every_steps,
        "checkpoint.eval_episodes": config.eval_episodes,
    }
    for name, value in counts.items():
        if value < 1:
            raise ValueError(f"{path}: {name} must be at least 1, not {value}")
    if config.ppo.n_envs > MAX_CARS:
        raise ValueError(f"{path}: ppo.n_envs must be at most {MAX_CARS}, not {config.ppo.n_envs}")
    # PPO normalizes advantages over a batch, which takes at least two samples.
    if config.ppo.batch_size < 2 or config.ppo.n_envs * config.ppo.n_steps < 2:
        raise ValueError(
            f"{path}: ppo.batch_size and ppo.n_envs * ppo.n_steps must each be at least 2"
        )


def check_residual(path: Path, config: TrainConfig) -> None:
    """A residual run nudges PD, so its policy must start at a zero action: the action
    head starts zeroed, and an action bias would be silently ignored."""
    residual = config.residual
    if residual is None:
        return
    if residual.base != "pd":
        raise ValueError(f'{path}: residual.base must be "pd", not {residual.base!r}')
    if not residual.scale > 0.0:
        raise ValueError(f"{path}: residual.scale must be above 0, not {residual.scale}")
    if config.ppo.initial_action_bias != 0.0:
        raise ValueError(
            f"{path}: with residual control set ppo.initial_action_bias to 0 (a zero action "
            "is exactly PD); a bias of −1 would start by pulling every throttle down"
        )


def check_controller(path: Path, config: TrainConfig) -> None:
    """ "ai" or "hybrid". A Hybrid run hands the policy the whole car (not a residual
    nudge) and is scored by the Rust Hybrid eval, which always runs a stage's hardest
    level, so its curriculum must start there."""
    if config.controller not in ("ai", "hybrid"):
        raise ValueError(f'{path}: controller must be "ai" or "hybrid", not {config.controller!r}')
    if config.controller != "hybrid":
        return
    if config.residual is not None:
        raise ValueError(f'{path}: controller "hybrid" cannot be used with residual control')
    if not config.curriculum_start_at_hardest:
        raise ValueError(
            f'{path}: controller "hybrid" needs curriculum.start_at_hardest: true (its '
            "checkpoint eval runs each stage at its hardest level)"
        )
    if config.ppo.activation != "tanh":
        raise ValueError(
            f'{path}: controller "hybrid" needs ppo.activation: tanh (its checkpoints are '
            "scored as the exported policy, and export supports tanh MLPs only)"
        )
    if not set(config.stages) & set(UPSETTING_STAGES):
        raise ValueError(
            f'{path}: controller "hybrid" needs one of stages {UPSETTING_STAGES}: the others '
            "almost never tip the car past the gate, so the AI would never fly"
        )


def check_simulator(path: Path, config: TrainConfig) -> None:
    """ "rapier" or "mujoco". MuJoCo refuses what it does not have yet, before the run
    starts rather than when a stage unlocks."""
    if config.simulator not in SIMULATORS:
        raise ValueError(f"{path}: simulator must be one of {SIMULATORS}, not {config.simulator!r}")
    if config.simulator != "mujoco":
        return
    unsupported = {
        "residual control": config.residual is not None,
        "controller: hybrid": config.controller == "hybrid",
        "play_moments": config.play_moments is not None,
    }
    used = [name for name, present in unsupported.items() if present]
    if used:
        raise ValueError(f"{path}: simulator: mujoco does not support {', '.join(used)} yet")


def check_scenario_stage(path: Path, config: TrainConfig) -> None:
    """A stage G run trains on MuJoCo, takes wind and shoves from the obstacle settings,
    and scores only on validation seeds: its checkpoint evals use `eval_episodes` seeds
    from `eval_seed`, and each checkpoint's promotion eval the next block after them."""
    if SCENARIO_STAGE not in config.stages:
        return
    if config.simulator != "mujoco":
        raise ValueError(f'{path}: stage {SCENARIO_STAGE} needs simulator: "mujoco"')
    if OutsideForces.of(config.inputs.scenarios_toml).strength > 0:
        raise ValueError(
            f"{path}: outside_forces.strength does not apply to stage {SCENARIO_STAGE}: set "
            "obstacles.conditions.wind and obstacles.conditions.shoves instead"
        )
    checkpoints = config.total_steps // config.checkpoint_every_steps + 1
    seeds_used = (checkpoints + 1) * config.eval_episodes
    last = VALIDATION_SEEDS.stop - seeds_used
    if not VALIDATION_SEEDS.start <= config.eval_seed <= last:
        raise ValueError(
            f"{path}: with stage {SCENARIO_STAGE}, checkpoint.eval_seed must be "
            f"{VALIDATION_SEEDS.start} to {last}, so that all {seeds_used} eval seeds of the "
            f"run are validation seeds, not {config.eval_seed}"
        )


def check_play_moments(path: Path, config: TrainConfig) -> None:
    """A share of the episodes, and a moments file that is there."""
    play = config.play_moments
    if play is None:
        return
    if not 0.0 < play.share <= 1.0:
        raise ValueError(
            f"{path}: play_moments.share must be above 0 and at most 1, not {play.share} "
            "(leave the section out to train without moments)"
        )
    if not play.path().is_file():
        raise ValueError(
            f"{path}: play_moments.file {play.path()} does not exist; download it with "
            "python -m ninelives.pull_moments"
        )


def check_stages(path: Path, config: TrainConfig) -> None:
    """At least one known stage, none twice, and a weight above zero for each: a stage
    with weight 0 would unlock but never run, so its window would never fill and the
    stages after it would never unlock."""
    stages = config.stages
    if not stages or len(set(stages)) != len(stages):
        raise ValueError(f"{path}: stages must list at least one stage, each once")
    for stage in stages:
        if stage not in ALL_STAGE_NAMES:
            raise ValueError(f"{path}: stage {stage!r} is not one of {ALL_STAGE_NAMES}")
        weight = config.stage_weights.get(stage)
        if weight is None or not weight > 0.0:
            raise ValueError(
                f"{path}: curriculum.stage_weights needs a weight above 0 for stage {stage} "
                "(leave a stage out of `stages` instead of giving it weight 0)"
            )


def share_of_episodes(value: object) -> float:
    """`randomize_share` as a number from 0 to 1, or an error saying what is wrong."""
    share = float(value)  # type: ignore[arg-type]
    if not 0.0 <= share <= 1.0:
        raise ValueError(f"randomize_share must be between 0 and 1, not {value!r}")
    return share

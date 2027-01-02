"""Reads any of the three kinds of training YAML into the settings of one run:

- a file that names every value (configs/train/base.yaml);
- a setup made of parts: presets from configs/parts/ and single values, on top of
  base.yaml and the simulator's TOML files (docs/training-setup.md);
- a run's saved settings (saved_settings.py).

A value set later wins: base, preset, `set`, command line. Everything wrong is refused
here, before a run folder is made.
"""

import copy
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

import yaml

from ninelives.saved_settings import StartRecord, is_saved, load_saved
from ninelives.setup_parts import (
    NO_CHANGE,
    PARTS,
    TOML_SOURCES,
    Setting,
    catalog,
    setting_of,
    shown_values,
)
from ninelives.setup_values import (
    check_range,
    checked_value,
    closest,
    flattened_keys,
    kind_of,
    parse_assignment,
)
from ninelives.sim_config import (
    AIR_MODELS,
    CARS,
    CONFIGS_DIR,
    DEFAULT_AIR,
    DEFAULT_CAR,
    SimInputs,
    load_sim_config,
    override_reward_weights,
)
from ninelives.toml_edit import set_toml_value
from ninelives.train_config import (
    ALL_STAGE_NAMES,
    SCENARIO_STAGE,
    YAML_PATHS,
    PlayMomentsSettings,
    PpoSettings,
    ResidualSettings,
    TrainConfig,
    nested,
    read_train_config,
    train_values,
)
from ninelives_sim import MujocoEval, check_scenario

BASE_PATH = CONFIGS_DIR / "train" / "base.yaml"
PARTS_DIR = CONFIGS_DIR / "parts"
# While this file is there, no setup with parts may change a world setting.
FREEZE_PATH = CONFIGS_DIR / "freeze.json"
COMMAND_LINE = "command line"
# Training settings whose kind base.yaml's value does not show.
KINDS = {
    "stages.curriculum.advance_at": "float or list",
    "stages.curriculum.unlock.every_steps": "int or none",
    "controller.residual.base": "str",
    "controller.residual.scale": "float",
    "controller.residual.force_scaled": "bool",
    "controller.residual.gated": "bool",
    "run.play_moments.file": "str",
    "run.play_moments.share": "float",
}
# A value from a preset, from the setup's `set` or from the command line.
Layer = tuple[str, Any, str]


@dataclass
class Setup:
    """One run's settings and where they came from."""

    path: Path
    config: TrainConfig
    # The file's mapping (a file naming every value: with `--set` applied).
    raw: dict[str, Any]
    has_parts: bool = False
    # Where each setting that is not from a base file came from.
    sources: dict[str, str] = field(default_factory=dict)
    # What a run's saved settings say it started from.
    start: StartRecord | None = None


def load_setup(path: Path, assignments: Sequence[str] = ()) -> Setup:
    """The setup in `path` with each `name=value` of `assignments` applied."""
    raw = yaml.safe_load(path.read_text())
    if isinstance(raw, dict) and is_saved(raw):
        if assignments:
            raise ValueError(f"{path}: --set cannot change a run's saved settings")
        config, start = load_saved(path, raw)
        return Setup(path, config, raw, start=start)
    if isinstance(raw, dict) and "parts" in raw:
        return load_parts(path, raw, assignments)
    return load_full(path, raw, assignments)


def old_paths(inputs: SimInputs) -> dict[str, str]:
    """Each `section.key` name of a file that names every value, and its setting name."""
    paths = [path for name, path in YAML_PATHS.items() if name not in ("ppo", "stage_weights")]
    paths += [f"ppo.{item.name}" for item in fields(PpoSettings)]
    paths += [f"curriculum.stage_weights.{stage}" for stage in ALL_STAGE_NAMES]
    names = {path: setting_of("train", path).name for path in paths}
    for section, settings in (
        ("residual", ResidualSettings),
        ("play_moments", PlayMomentsSettings),
    ):
        for item in fields(settings):
            names[f"{section}.{item.name}"] = f"{names[section]}.{item.name}"
    for setting, _ in catalog({}, inputs).values():
        if setting.source == "reward":
            names[f"reward_overrides.{setting.path.removeprefix('weights.')}"] = setting.name
    return names


def changed_settings(
    raw: dict[str, Any],
    assignment: str,
    check: Callable[[str, Any], Any] = lambda _, value: value,
) -> dict[str, Any]:
    """A copy of `raw`, a file that names every value, with `--set assignment` applied;
    `check(setting name, value)` refuses or converts each value."""
    inputs = SimInputs.read()
    names = old_paths(inputs)
    by_setting = {name: path for path, name in names.items()}
    in_texts = {
        name for name, (setting, _) in catalog({}, inputs).items() if setting.source != "train"
    }
    changed = copy.deepcopy(raw)
    for name, value in parse_assignment(assignment):
        path = by_setting.get(name, name)
        if path == name and name in in_texts:
            raise ValueError(f"--set {name} needs a setup with parts (docs/training-setup.md)")
        keys = path.split(".")
        if keys[0] == "reward_overrides" and len(keys) > 1:
            keys = ["reward_overrides", ".".join(keys[1:])]
            changed.setdefault("reward_overrides", {})
        section = changed
        for depth, key in enumerate(keys[:-1], start=1):
            section = section.get(key)
            if not isinstance(section, dict):
                raise ValueError(f"--set: {'.'.join(keys[:depth])} is not a section of the config")
        if path in names:
            value = check(names[path], value)
        elif not any(known.startswith(f"{path}.") for known in names):
            raise ValueError(f"--set: unknown setting {name}{closest(name, {*names, *by_setting})}")
        section[keys[-1]] = value
    return changed


def load_full(path: Path, raw: dict[str, Any], assignments: Sequence[str]) -> Setup:
    """A file that names every value. Without `--set` it is read as it always was."""
    original = read_train_config(raw, path)
    if not assignments:
        return Setup(path, original, raw)
    values = train_values(original)
    names = old_paths(original.inputs)
    current = {names[key]: value for key, value in values.items() if key in names}
    changed: dict[str, str] = {}

    def check(name: str, value: object) -> Any:  # noqa: ANN401
        changed[name] = COMMAND_LINE
        kind = KINDS.get(name) or kind_of(current.get(name, 0.0))
        return checked_value(name, value, kind)

    for assignment in assignments:
        raw = changed_settings(raw, assignment, check)
    config = read_train_config(raw, path, original.inputs)
    for key, value in train_values(config).items():
        if names.get(key) in changed:
            check_range(names[key], value)
    check_simulator_texts(path, config, changed)
    return Setup(path, config, raw, sources=changed)


def check_simulator_texts(path: Path, config: TrainConfig, changed: dict[str, str]) -> None:
    """Has the simulator read the texts, so that it refuses a value out of range now.
    With stage G it also draws one scenario, which refuses obstacle settings that leave
    nothing to draw."""
    try:
        for stage in ("A", SCENARIO_STAGE):
            if stage == SCENARIO_STAGE and stage not in config.stages:
                continue
            sim_config = load_sim_config(
                config.mode,
                stage,
                reward_overrides=config.reward_overrides,
                inputs=config.inputs,
            )
            if stage == SCENARIO_STAGE:
                # Not an eval: that has nothing to fly when this one seed is impossible.
                check_scenario(sim_config, config.eval_seed)
            else:
                MujocoEval("pd", sim_config, 1, config.eval_seed, None)
    except ValueError as error:
        raise ValueError(f"{path}: {error} (changed here: {', '.join(changed)})") from error


def load_parts(path: Path, raw: dict[str, Any], assignments: Sequence[str]) -> Setup:
    """A setup made of parts."""
    unknown = set(raw) - {"parts", "set"}
    if unknown:
        name = sorted(map(str, unknown))[0]
        raise ValueError(f"{path}: unknown key {name!r}{closest(name, ('parts', 'set'))}")
    layers = preset_layers(path, mapping_of(path, raw, "parts"))
    layers += [
        (name, value, path.name) for name, value in flattened_keys(mapping_of(path, raw, "set"))
    ]
    layers += command_layers(assignments)
    car = chosen_car(path, layers)
    air = chosen_air(path, layers)
    base = base_values()
    try:
        inputs = SimInputs.read(car, air)
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    known = catalog(base, inputs)
    values, sources = apply_layers(path, known, layers)
    changes = {name: value for name, value in values.items() if value != known[name][1]}
    world = [name for name in changes if known[name][0].world]
    # `known` already holds the chosen car's and air's values, so neither swap is in
    # `changes`.
    if air != DEFAULT_AIR:
        world.insert(0, "air.model")
    if car != DEFAULT_CAR:
        world.insert(0, "car.name")
    check_freeze(path, world)
    listed = changes.get("stages.list", base["stages"])
    weights = {
        stage: changes.get(f"stages.weights.{stage}", known[f"stages.weights.{stage}"][1])
        for stage in listed
    }
    check_weights(path, listed, weights)
    config = build_config(path, base, inputs, known, changes)
    check_simulator_texts(path, config, sources)
    return Setup(path, config, raw, has_parts=True, sources=sources)


def mapping_of(path: Path, raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{path}: {key} must be a mapping of names to values, not {value!r}")
    return value


def preset_names(part: str) -> list[str]:
    """The presets of `part`, the one that changes nothing first."""
    return [NO_CHANGE, *sorted(file.stem for file in (PARTS_DIR / part).glob("*.yaml"))]


def preset_layers(path: Path, chosen: dict[str, Any]) -> list[Layer]:
    layers: list[Layer] = []
    for part, preset in chosen.items():
        if part not in PARTS:
            raise ValueError(f"{path}: unknown part {part!r}{closest(str(part), PARTS)}")
        names = preset_names(part)
        if preset not in names:
            raise ValueError(
                f"{path}: unknown {part} preset {preset!r}{closest(str(preset), names)}"
            )
        if preset == NO_CHANGE:
            continue
        file = PARTS_DIR / part / f"{preset}.yaml"
        held = yaml.safe_load(file.read_text())
        if not isinstance(held, dict) or not held:
            raise ValueError(f"{file}: a preset is a mapping of {part} settings to values")
        source = f"preset {part}/{preset}"
        layers += [(f"{part}.{key}", value, source) for key, value in flattened_keys(held)]
    return layers


def command_layers(assignments: Sequence[str]) -> list[Layer]:
    """`--set` values; a setup with parts also takes the `section.key` names."""
    if not assignments:
        return []
    names = old_paths(SimInputs.read())
    return [
        (names.get(name, name), value, COMMAND_LINE)
        for assignment in assignments
        for name, value in parse_assignment(assignment)
    ]


def chosen_car(path: Path, layers: list[Layer]) -> str:
    """The car comes first: it decides which vehicle and modes texts the rest change."""
    car = DEFAULT_CAR
    for name, value, _ in layers:
        if name == "car.name":
            car = value
    if not isinstance(car, str) or car not in CARS:
        raise ValueError(f"{path}: car.name {car!r} is not a car{closest(str(car), CARS)}")
    return car


def chosen_air(path: Path, layers: list[Layer]) -> str:
    """The air model comes with the car: it decides what the modes text holds."""
    air = DEFAULT_AIR
    for name, value, _ in layers:
        if name == "air.model":
            air = value
    if not isinstance(air, str) or air not in AIR_MODELS:
        hint = closest(str(air), AIR_MODELS)
        raise ValueError(f"{path}: air.model {air!r} is not an air model{hint}")
    return air


def base_values() -> dict[str, Any]:
    """base.yaml's training settings, on MuJoCo."""
    values = train_values(read_train_config(yaml.safe_load(BASE_PATH.read_text()), BASE_PATH))
    values["simulator"] = "mujoco"
    return values


def apply_layers(
    path: Path, known: dict[str, tuple[Setting, Any]], layers: list[Layer]
) -> tuple[dict[str, Any], dict[str, str]]:
    """The value and source of every setting the layers give, checked by name and type."""
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for name, value, source in layers:
        where = f"{path}: {source}" if source != path.name else str(path)
        if name not in known:
            raise ValueError(f"{where}: unknown setting {name}{closest(name, known)}")
        setting, current = known[name]
        if setting.refused:
            raise ValueError(f"{where}: {name} cannot be set: {setting.refused}")
        length = None
        if setting.source in TOML_SOURCES and isinstance(current, list):
            length = len(current)
        kind = KINDS.get(name) or ("float" if current is None else kind_of(current))
        try:
            values[name] = checked_value(name, value, kind, length)
            check_range(name, values[name])
            check_on_mujoco(name, values[name])
        except ValueError as error:
            raise ValueError(f"{where}: {error}") from error
        sources[name] = source
    return values, sources


def check_on_mujoco(name: str, value: Any) -> None:  # noqa: ANN401
    """The values MuJoCo training cannot run (ADR-004)."""
    if name == "controller.kind" and value != "ai":
        raise ValueError(f"controller.kind must be ai: MuJoCo has no {value!r} controller")


def check_weights(path: Path, stages: list[str], weights: dict[str, Any]) -> None:
    """A preset or setup that adds a stage base.yaml lacks must give it a weight."""
    for stage in stages:
        if weights.get(stage) is None:
            raise ValueError(f"{path}: stages.list holds {stage}, so set stages.weights.{stage}")


def check_freeze(path: Path, world_changes: list[str]) -> None:
    if world_changes and FREEZE_PATH.exists():
        raise ValueError(
            f"{path}: {FREEZE_PATH.name} locks the world settings, and this setup changes "
            f"{', '.join(world_changes)}"
        )


def build_config(
    path: Path,
    base: dict[str, Any],
    inputs: SimInputs,
    known: dict[str, tuple[Setting, Any]],
    changes: dict[str, Any],
) -> TrainConfig:
    """`base` and `inputs` with `changes`, each written where its value lives."""
    train = dict(base)
    texts = {source: getattr(inputs, name) for source, name in TOML_SOURCES.items()}
    for name, value in changes.items():
        setting = known[name][0]
        if setting.source == "train":
            train[setting.path] = value
        elif setting.source in texts:
            try:
                texts[setting.source] = set_toml_value(texts[setting.source], setting.path, value)
            except ValueError as error:
                raise ValueError(f"{path}: {name}: {error}") from error
    changed = {TOML_SOURCES[source]: text for source, text in texts.items()}
    edited = SimInputs(car=inputs.car, pieces_json=inputs.pieces_json, urdf=inputs.urdf, **changed)
    return read_train_config(nested(train), path, edited)


def effective_values(setup: Setup) -> dict[str, tuple[Setting, Any]]:
    """Every setting of `setup` and the value it trains with, by name; a full file's
    reward overrides are applied to its reward values."""
    config = setup.config
    reward_toml = override_reward_weights(config.inputs.reward_toml, config.reward_overrides)
    return shown_values(train_values(config), replace(config.inputs, reward_toml=reward_toml))

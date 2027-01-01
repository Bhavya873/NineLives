"""A run's full final settings (`runs/<id>/settings.yaml`, and one file per trial): every
value, the car, the simulator's texts and their hash. `train --config` on the file starts
the same run without reading base.yaml, a preset or a TOML file."""

import hashlib
import json
import shutil
import tomllib
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

import yaml

from ninelives.safe_files import write_atomically
from ninelives.sim_config import CONFIGS_DIR, SimInputs
from ninelives.train_config import TrainConfig, nested, read_train_config, train_values

SETTINGS_FILE = "settings.yaml"
# The files of a checkpoint folder a run started from reads (train.warm_start).
CHECKPOINT_FILES = ("model.zip", "vecnormalize.pkl", "state.json")
# The texts that are TOML: their hash ignores comments and layout.
TOML_TEXTS = (
    "vehicle_toml",
    "modes_toml",
    "scenarios_toml",
    "reward_toml",
    "controllers_toml",
    "approach_toml",
    "obstacles_toml",
)


@dataclass(frozen=True)
class StartRecord:
    """What a run started from besides its settings, with a hash of each file read."""

    # The checkpoint folder of --init-from and the hash of its files, or None.
    init_from: str | None = None
    init_from_hash: str | None = None
    keep_curriculum: bool = False
    # The hash of the play moments file, or None.
    play_moments_hash: str | None = None


def is_saved(raw: dict[str, Any]) -> bool:
    return "hash" in raw and "texts" in raw


def file_hash(paths: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        content = path.read_bytes()
        digest.update(f"{path.name}:{len(content)}:".encode() + content)
    return digest.hexdigest()


def checkpoint_hash(folder: Path) -> str:
    """Raises ValueError if `folder` is not a checkpoint a run could start from."""
    try:
        return file_hash([folder / name for name in CHECKPOINT_FILES])
    except OSError as error:
        raise ValueError(f"--init-from {folder} is not a checkpoint folder: {error}") from error


def start_record(
    config: TrainConfig, init_from: Path | None = None, keep_curriculum: bool = False
) -> StartRecord:
    """What a new run of `config` starts from."""
    play = config.play_moments
    return StartRecord(
        init_from=None if init_from is None else str(init_from.resolve()),
        init_from_hash=None if init_from is None else checkpoint_hash(init_from),
        keep_curriculum=init_from is not None and keep_curriculum,
        play_moments_hash=None if play is None else file_hash([play.path()]),
    )


def settings_hash(config: TrainConfig) -> str:
    """The same for two runs only if every setting, text and the car model are."""
    texts = asdict(config.inputs)
    # Settings saved before stage G hold no obstacle catalogue, and keep their hash.
    if not texts["obstacles_toml"]:
        del texts["obstacles_toml"]
    for name in TOML_TEXTS:
        if name in texts:
            texts[name] = tomllib.loads(texts[name])
    texts["pieces_json"] = json.loads(texts["pieces_json"])
    content = {"train": train_values(config), "inputs": texts}
    text = json.dumps(content, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


class BlockDumper(yaml.SafeDumper):
    """Writes a text of several lines as a block, so the saved TOML stays readable."""


def represent_text(dumper: yaml.SafeDumper, text: str) -> yaml.ScalarNode:
    style = "|" if "\n" in text else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", text, style=style)


BlockDumper.add_representer(str, represent_text)


def saved_text(config: TrainConfig, start: StartRecord) -> str:
    texts = asdict(config.inputs)
    content = {
        "hash": settings_hash(config),
        "car": texts.pop("car"),
        "train": nested(train_values(config)),
        "start": asdict(start),
        "texts": texts,
    }
    return yaml.dump(content, Dumper=BlockDumper, sort_keys=False, allow_unicode=True)


def save_settings_once(folder: Path, config: TrainConfig) -> Path:
    """The full settings of `config` as `folder/<hash>.yaml`, written once per hash."""
    path = folder / f"{settings_hash(config)}.yaml"
    if not path.exists():
        write_atomically(path, saved_text(config, start_record(config)))
    return path


def read_saved(path: Path, raw: dict[str, Any]) -> tuple[TrainConfig, StartRecord]:
    """The settings and start of the saved file `raw`, read from `path`; refused if it
    was edited."""
    try:
        inputs = SimInputs(car=raw["car"], **raw["texts"])
        start = StartRecord(**raw["start"])
        config = read_train_config(raw["train"], path, inputs)
        found = settings_hash(config)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{path}: not a complete saved settings file: {error!r}") from error
    if found != raw["hash"]:
        raise ValueError(
            f"{path}: its hash does not match its settings, so it was edited or comes from "
            "other code; change a setup file, not a saved one"
        )
    return config, start


def load_saved(path: Path, raw: dict[str, Any]) -> tuple[TrainConfig, StartRecord]:
    """`read_saved` to start a run from: also refused if a file it needs has changed."""
    config, start = read_saved(path, raw)
    check_start_files(path, config, start)
    return config, start


def check_start_files(path: Path, config: TrainConfig, start: StartRecord) -> None:
    """The files a saved run reads besides itself must be as they were."""
    approach = (CONFIGS_DIR / "approach.toml").read_text()
    if tomllib.loads(approach) != tomllib.loads(config.inputs.approach_toml):
        raise ValueError(
            f"{path}: configs/approach.toml has changed since this run, and it is compiled "
            "into the simulator"
        )
    if start.init_from is not None:
        if checkpoint_hash(Path(start.init_from)) != start.init_from_hash:
            raise ValueError(f"{path}: the checkpoint {start.init_from} has changed")
    if start.play_moments_hash is not None and config.play_moments is not None:
        moments = config.play_moments.path()
        if not moments.is_file() or file_hash([moments]) != start.play_moments_hash:
            raise ValueError(f"{path}: the play moments file {moments} is missing or changed")


def differing_settings(saved: TrainConfig, now: TrainConfig) -> list[str]:
    """The names of the settings and texts in which two configs differ."""
    before, after = train_values(saved), train_values(now)
    names = sorted(key for key in {*before, *after} if before.get(key) != after.get(key))
    texts = [
        item.name
        for item in fields(SimInputs)
        if getattr(saved.inputs, item.name) != getattr(now.inputs, item.name)
    ]
    # Settings saved before stage G hold no obstacle catalogue, so there is none to compare.
    if not saved.inputs.obstacles_toml:
        texts = [name for name in texts if name != "obstacles_toml"]
    return names + texts


def copy_toml_configs(destination: Path) -> None:
    """The repo's simulator configs, as a run or an MLflow start keeps them."""
    # A run killed before its first checkpoint starts again in the same folder.
    ignore = shutil.ignore_patterns("train", "parts")
    shutil.copytree(CONFIGS_DIR, destination, ignore=ignore, dirs_exist_ok=True)

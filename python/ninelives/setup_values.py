"""What a setting may be: reading `--set` text, finding the setting a name means and
checking a value's type and range."""

import difflib
import math
from collections.abc import Iterable
from typing import Any

import yaml

LARGEST_SEED = 2**32 - 1


def flattened_keys(mapping: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    """`(dotted name, value)` for every value of a nested mapping."""
    pairs: list[tuple[str, Any]] = []
    for key, value in mapping.items():
        if isinstance(value, dict):
            pairs.extend(flattened_keys(value, f"{prefix}{key}."))
        else:
            pairs.append((f"{prefix}{key}", value))
    return pairs


def parse_assignment(assignment: str) -> list[tuple[str, Any]]:
    """The `(name, value)` pairs of one `--set name=value`, the value read as YAML."""
    name, separator, text = assignment.partition("=")
    if not separator or not all(name.split(".")) or not text.strip():
        raise ValueError(f"--set needs section.key=value, not {assignment!r}")
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError(f"--set {assignment!r}: the value is not valid YAML") from error
    if isinstance(value, dict):
        return flattened_keys(value, f"{name}.")
    return [(name, value)]


def closest(name: str, names: Iterable[str]) -> str:
    """ "; did you mean x?" with the known name most like `name`."""
    found = difflib.get_close_matches(name, sorted(names), n=1, cutoff=0.0)
    return f"; did you mean {found[0]}?" if found else ""


def kind_of(value: object) -> str:
    """The kind of value a setting holding `value` takes."""
    if isinstance(value, list):
        return f"list of {kind_of(value[0])}"
    return type(value).__name__


def checked_value(name: str, value: object, kind: str, length: int | None = None) -> Any:  # noqa: ANN401
    """`value` as the setting `name` of `kind` takes it (YAML reads `3e-4` as text and
    `30` as a whole number). A list must have `length` items, if given."""
    if kind in ("NoneType", "dict"):
        # A whole optional section, such as `residual`: train_config checks it.
        return value
    if kind == "int or none":
        return None if value is None else checked_value(name, value, "int")
    if kind == "float or list":
        item = "list of float" if isinstance(value, list) else "float"
        return checked_value(name, value, item)
    if kind.startswith("list of "):
        if not isinstance(value, list) or (length is not None and len(value) != length):
            size = "a list" if length is None else f"a list of {length}"
            raise ValueError(f"{name} must be {size}, not {value!r}")
        return [checked_value(name, item, kind.removeprefix("list of ")) for item in value]
    if kind == "float":
        return finite_number(name, value)
    wanted = {"bool": bool, "int": int, "str": str}[kind]
    if type(value) is not wanted:
        words = {"bool": "true or false", "int": "a whole number", "str": "text"}[kind]
        raise ValueError(f"{name} must be {words}, not {value!r}")
    return value


def finite_number(name: str, value: object) -> float:
    number = value
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            number = None
    if isinstance(number, bool) or not isinstance(number, int | float):
        raise ValueError(f"{name} must be a number, not {value!r}")
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number: the settings cannot store {value!r}")
    return float(number)


def at_least(low: float) -> tuple[str, Any]:
    return f"at least {low}", lambda value: value >= low


ABOVE_ZERO = ("above 0", lambda value: value > 0)
FROM_0_TO_1 = ("from 0 to 1", lambda value: 0 <= value <= 1)
# Training settings that would otherwise fail deep inside a run, or not at all. The
# simulator checks its own values, and train_config the other training ones.
RANGES: dict[str, tuple[str, Any]] = {
    "ppo.n_steps": at_least(1),
    "ppo.n_epochs": at_least(1),
    "ppo.learning_rate": ABOVE_ZERO,
    "ppo.gamma": FROM_0_TO_1,
    "ppo.gae_lambda": FROM_0_TO_1,
    "ppo.clip_range": ABOVE_ZERO,
    "ppo.ent_coef": at_least(0),
    "ppo.net_arch": ("a list of widths of at least 1", lambda v: bool(v) and min(v) >= 1),
    "observation.clip_obs": ABOVE_ZERO,
    "run.total_steps": at_least(1),
    "run.seed": (f"from 0 to {LARGEST_SEED}", lambda value: 0 <= value <= LARGEST_SEED),
    "stages.curriculum.advance_at": (
        "from 0 to 1, or a list of such numbers",
        lambda v: all(0 <= item <= 1 for item in (v if isinstance(v, list) else [v])),
    ),
    "stages.curriculum.unlock.every_steps": (
        "at least 1, or left empty",
        lambda value: value is None or value >= 1,
    ),
}


def check_range(name: str, value: object) -> None:
    if name not in RANGES:
        return
    words, allowed = RANGES[name]
    if not allowed(value):
        raise ValueError(f"{name} must be {words}, not {value!r}")

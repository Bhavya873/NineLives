"""Saved stage G scenarios (crates/nl-rules/src/scenario.rs): reading them from a file or a
folder, writing the ones a run drew, and counting how each obstacle went."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ninelives_sim import scenario_header, text_hash


@dataclass(frozen=True)
class SavedScenario:
    """One checked scenario file: `name` is what errors call it."""

    name: str
    text: str
    car: str
    mode: str
    seed: int
    obstacles_hash: str

    @classmethod
    def of(cls, name: str, text: str) -> "SavedScenario":
        """The scenario in `text`, refusing a bad one with its name and the field."""
        try:
            car, mode, seed, obstacles_hash = scenario_header(text)
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from error
        return cls(name, text, car, mode, seed, obstacles_hash)


def read_scenarios(path: Path) -> list[SavedScenario]:
    """The scenario in the file `path`, or every `*.json` of the folder `path` by name.
    One eval flies one car in one mode, so the files must share both."""
    files = sorted(path.glob("*.json")) if path.is_dir() else [path]
    if not files:
        raise ValueError(f"{path} holds no scenario files (*.json)")
    try:
        scenarios = [SavedScenario.of(str(file), file.read_text()) for file in files]
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"cannot read the scenarios in {path}: {error}") from error
    for field in ("car", "mode"):
        found = sorted({getattr(scenario, field) for scenario in scenarios})
        if len(found) > 1:
            raise ValueError(f"{path} mixes {field}s {found}; fly them in separate evals")
    return scenarios


def write_scenarios(folder: Path, texts: Sequence[str]) -> None:
    """Writes each scenario file text to `folder`/seed_<seed>.json; never over a file."""
    files = [folder / f"seed_{json.loads(text)['seed']}.json" for text in texts]
    existing = [file for file in files if file.exists()]
    if existing:
        raise ValueError(f"{existing[0]} exists; save scenarios to an empty folder")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for file, text in zip(files, texts, strict=True):
            file.write_text(text)
    except OSError as error:
        raise ValueError(f"cannot save the scenarios to {folder}: {error}") from error


def flown_hash(scenarios: Sequence[SavedScenario]) -> str:
    """The obstacle settings hash every scenario states; if they differ, one hash of them
    all, so that reports of different mixes never look alike."""
    hashes = sorted({scenario.obstacles_hash for scenario in scenarios})
    return hashes[0] if len(hashes) == 1 else text_hash(hashes)


def obstacle_counts(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, dict[str, int]]]:
    """`{obstacle: {variation: {"episodes": n, "successes": k}}}` of stage G's rows."""
    counts: dict[str, dict[str, dict[str, int]]] = {}
    for row in sorted(rows, key=lambda row: (row["obstacle"], row["variation"])):
        variations = counts.setdefault(row["obstacle"], {})
        count = variations.setdefault(row["variation"], {"episodes": 0, "successes": 0})
        count["episodes"] += 1
        count["successes"] += int(row["success"])
    return counts

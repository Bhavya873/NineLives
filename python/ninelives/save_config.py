"""`configs/save_planner.toml`, read and checked."""

import math
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar, cast

from ninelives.save_flights import CONTROL_STEPS_PER_S
from ninelives.sim_config import CONFIGS_DIR
from ninelives.train_config import ALL_STAGE_NAMES, STAGE_NAMES
from ninelives_sim import nozzle_names

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

CONFIG_PATH = CONFIGS_DIR / "save_planner.toml"
METHODS = ("smooth", "cma")
CONTROLLERS = ("pd", "ai", "hybrid")
GUESSES = ("pd", "ai", "none")
MODES = ("realistic", "arcade")
Settings = TypeVar("Settings", bound="DataclassInstance")


@dataclass(frozen=True)
class SearchSettings:
    # The search that labels starts.
    method: str
    guesses: tuple[str, ...]
    tries_per_start: int
    # Tries per guess and round.
    population: int
    nozzle_groups: tuple[tuple[str, ...], ...]
    smooth_points: int
    smooth_sigma_first: float
    smooth_sigma_last: float
    cma_step_s: float
    cma_sigma: float
    random_seed: int
    # The length of the window the offsets cover, by stage.
    window_s: dict[str, float]


@dataclass(frozen=True)
class Study:
    """The starts the search was chosen on: the first from `first_seed` that PD, the AI
    and the Hybrid all lose."""

    stage: str
    mode: str
    first_seed: int
    plot_starts: int
    plot_tries: int
    compare_starts: int
    # The smooth search must land this share more than CMA-ES to be kept.
    keep_margin: float


@dataclass(frozen=True)
class Sample:
    """The starts of `count` seeds from `first_seed`, or those of them with `preset`."""

    stage: str
    mode: str
    first_seed: int
    count: int
    preset: str | None = None
    # How many starts the preset filter must leave.
    expected: int | None = None


@dataclass(frozen=True)
class PlannerConfig:
    search: SearchSettings
    study: Study
    samples: dict[str, Sample]
    # The difficulties `scenario_count` counts stage G scenarios at.
    difficulty_bands: tuple[float, ...]


def require(passed: bool, problem: str) -> None:
    if not passed:
        raise ValueError(f"save planner config: {problem}")


def build(kind: type[Settings], table: object, where: str) -> Settings:
    """`kind` from a TOML table that holds exactly its fields (defaults may be left out)."""
    require(isinstance(table, dict), f"{where} must be a table")
    table = cast(dict[str, object], table)
    known = {field.name for field in fields(kind)}
    needed = {field.name for field in fields(kind) if field.default is not None}
    require(needed <= set(table), f"{where} lacks {sorted(needed - set(table))}")
    require(set(table) <= known, f"{where} has unknown settings {sorted(set(table) - known)}")
    return kind(**table)


def positive(value: object) -> bool:
    return isinstance(value, int | float) and math.isfinite(value) and value > 0


def whole(value: object, least: int) -> bool:
    return type(value) is int and value >= least


def names(value: object, where: str) -> tuple[str, ...]:
    require(
        isinstance(value, list) and all(isinstance(name, str) for name in value),
        f"{where} must be a list of names",
    )
    return tuple(cast(list[str], value))


def check_search(search: SearchSettings) -> None:
    require(search.method in METHODS, f"search.method must be one of {METHODS}")
    require(
        bool(search.guesses)
        and set(search.guesses) <= set(GUESSES)
        and len(set(search.guesses)) == len(search.guesses),
        f"search.guesses must be different names among {GUESSES}",
    )
    require(whole(search.population, 2), "search.population must be at least 2")
    check_tries(search, search.tries_per_start, "search.tries_per_start")
    grouped = [name for group in search.nozzle_groups for name in group]
    require(
        bool(grouped) and set(grouped) <= set(nozzle_names()) and len(set(grouped)) == len(grouped),
        "search.nozzle_groups must name existing nozzles, each at most once",
    )
    require(
        whole(search.smooth_points, 6) and search.smooth_points <= 10,
        "search.smooth_points must be 6 to 10",
    )
    for name in ("smooth_sigma_first", "smooth_sigma_last", "cma_step_s", "cma_sigma"):
        require(positive(getattr(search, name)), f"search.{name} must be above 0")
    require(
        search.smooth_sigma_last <= search.smooth_sigma_first,
        "search.smooth_sigma_last must not be above smooth_sigma_first",
    )
    require(whole(search.random_seed, 0), "search.random_seed must be 0 or more")
    require(
        isinstance(search.window_s, dict) and set(search.window_s) == set(ALL_STAGE_NAMES),
        f"search.window_s needs exactly the stages {ALL_STAGE_NAMES}",
    )
    require(all(map(positive, search.window_s.values())), "search.window_s must be above 0")
    hold_steps = round(search.cma_step_s * CONTROL_STEPS_PER_S)
    require(hold_steps >= 1, "search.cma_step_s must be at least one control step")
    shortest = max(hold_steps, search.smooth_points)
    require(
        all(round(s * CONTROL_STEPS_PER_S) >= shortest for s in search.window_s.values()),
        f"search.window_s must each be at least {shortest} control steps",
    )


def check_tries(search: SearchSettings, tries: object, where: str) -> None:
    round_size = search.population * len(search.guesses)
    require(whole(tries, round_size), f"{where} must be at least one round, {round_size}")


def check_starts(starts: Study | Sample, where: str) -> None:
    require(starts.stage in STAGE_NAMES, f"{where}.stage must be one of {STAGE_NAMES}")
    require(starts.mode in MODES, f"{where}.mode must be one of {MODES}")
    require(whole(starts.first_seed, 0), f"{where}.first_seed must be 0 or more")


def difficulty_bands(table: object) -> tuple[float, ...]:
    """The bands of the `[count]` table."""
    require(
        isinstance(table, dict) and set(table) == {"difficulty_bands"},
        "[count] holds difficulty_bands",
    )
    bands = cast(dict[str, object], table)["difficulty_bands"]
    require(
        isinstance(bands, list)
        and bool(bands)
        and all(type(band) in (int, float) and 0 <= band <= 1 for band in bands)
        and bands == sorted(set(bands)),
        "count.difficulty_bands must be different difficulties from 0 to 1, rising",
    )
    return tuple(float(band) for band in cast(list[float], bands))


def load_planner_config(path: Path = CONFIG_PATH) -> PlannerConfig:
    """The planner's settings; an error names what is wrong."""
    with path.open("rb") as file:
        table = tomllib.load(file)
    require(
        set(table) == {"search", "study", "samples", "count"},
        "needs [search], [study], [samples] and [count]",
    )
    search = build(SearchSettings, table["search"], "search")
    require(isinstance(search.nozzle_groups, list), "search.nozzle_groups must be a list")
    search = SearchSettings(
        **{
            **vars(search),
            "guesses": names(search.guesses, "search.guesses"),
            "nozzle_groups": tuple(
                names(group, "each of search.nozzle_groups") for group in search.nozzle_groups
            ),
        }
    )
    check_search(search)
    study = build(Study, table["study"], "study")
    check_starts(study, "study")
    check_tries(search, study.plot_tries, "study.plot_tries")
    require(whole(study.plot_starts, 1), "study.plot_starts must be at least 1")
    require(whole(study.compare_starts, 1), "study.compare_starts must be at least 1")
    require(positive(study.keep_margin), "study.keep_margin must be above 0")
    require(isinstance(table["samples"], dict), "samples must be a table")
    samples = {}
    for name, entry in table["samples"].items():
        sample = build(Sample, entry, f"samples.{name}")
        check_starts(sample, f"samples.{name}")
        require(whole(sample.count, 1), f"samples.{name}.count must be at least 1")
        require(
            sample.preset is None or isinstance(sample.preset, str),
            f"samples.{name}.preset must be a name",
        )
        require(
            sample.expected is None or whole(sample.expected, 1),
            f"samples.{name}.expected must be at least 1",
        )
        samples[name] = sample
    return PlannerConfig(search, study, samples, difficulty_bands(table["count"]))

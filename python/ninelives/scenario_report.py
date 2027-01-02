"""Scores PD on the scenarios the generator makes, beside the count of which can be saved
(docs/EXPERIMENTS.md, "The generated scenarios"). MuJoCo only.

    python -m ninelives.scenario_report

It reads a `python -m ninelives.scenario_count` file (`--counts`; by default the one of the
same mode and car from seed 20600000) and refuses one made on another car, mode, simulator
or obstacle settings. For each of that file's difficulty bands PD flies stage G on the
validation seeds from `--first-seed`, which must stay within 20610000 to 20619999. Every
variation that is switched off is listed with what `build/cpp/hard_hits` measured of it and
PD's success with only that variation switched on, at difficulty 1.

Writes results/generated_scenarios.json, and `.partial` beside it while it runs. Trains
nothing.
"""

import argparse
import json
import logging
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from ninelives.compare import wilson_interval
from ninelives.eval import evaluate, positive_int
from ninelives.mujoco_batch import mujoco_provenance, refuse_faults
from ninelives.provenance import provenance
from ninelives.save_config import MODES, load_planner_config, require
from ninelives.save_planner import SAME_SIMULATOR, write, write_result
from ninelives.saved_scenarios import obstacle_counts
from ninelives.scenario_count import at_difficulty, count_path
from ninelives.sim_config import CARS, REPO_ROOT, SimInputs, load_sim_config
from ninelives.toml_edit import set_toml_value
from ninelives.train_config import SCENARIO_STAGE
from ninelives_sim import text_hash

log = logging.getLogger(__name__)

REPORT_PATH = REPO_ROOT / "results" / "generated_scenarios.json"
COUNT_FIRST_SEED = 20_600_000
# The validation seeds these PD flights own.
PD_SEEDS = range(20_610_000, 20_620_000)
# Seeds flown at once, which bounds the cars built at once.
BLOCK = 1000
# The most seeds a variation that is off is flown on, by itself.
OFF_SEEDS = 1000
# PD loads no policy, so the count's may differ from this checkout's.
SAME_SIMULATOR_AS_COUNT = tuple(key for key in SAME_SIMULATOR if key != "policy_hash")


def require_pd_seeds(first_seed: int, count: int) -> None:
    require(
        count >= 1 and first_seed >= PD_SEEDS.start and first_seed + count <= PD_SEEDS.stop,
        f"the PD flights take seeds {PD_SEEDS.start} to {PD_SEEDS.stop - 1} only, not {count} "
        f"from {first_seed}",
    )


def simulator_header(inputs: SimInputs, mode: str) -> dict[str, Any]:
    """What the PD flights are made with. Read before flying: the files may change."""
    config_json = load_sim_config(mode, SCENARIO_STAGE, inputs=inputs)
    return {**provenance(config_json, None), **mujoco_provenance(inputs.urdf)}


def read_counts(path: Path, inputs: SimInputs, mode: str) -> dict[str, Any]:
    """The count file at `path`, refused unless it is complete and of the car, mode,
    simulator and obstacle settings these flights fly."""
    try:
        counts = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not a count file: {error}") from error
    require(isinstance(counts, dict), f"{path} is not a count file: it holds no object")
    now = {"car": inputs.car, "mode": mode, "stage": SCENARIO_STAGE}
    now |= {key: simulator_header(inputs, mode)[key] for key in SAME_SIMULATOR_AS_COUNT}
    changed = [key for key, value in now.items() if counts.get(key) != value]
    require(not changed, f"{path} was counted with another {', '.join(changed)}: count again")
    bands = counts.get("bands", [])
    wanted = list(load_planner_config().difficulty_bands)
    require(
        [band["difficulty"] for band in bands] == wanted,
        f"{path} does not hold the difficulty bands {wanted}: count again",
    )
    for band in bands:
        text = at_difficulty(inputs, band["difficulty"]).obstacles_toml
        require(
            band["obstacles_hash"] == text_hash([text]),
            f"{path} was counted with other obstacle settings (obstacles_hash): count again",
        )
    return counts


def fly_pd(
    inputs: SimInputs, mode: str, first_seed: int, count: int
) -> tuple[list[dict[str, Any]], list[int]]:
    """PD on `count` stage G seeds from `first_seed`: one row per scenario flown, and the
    seeds whose scenarios are impossible."""
    rows: list[dict[str, Any]] = []
    rejected: list[int] = []
    stop = first_seed + count
    for start in range(first_seed, stop, BLOCK):
        episodes = min(BLOCK, stop - start)
        report = evaluate(
            "pd", SCENARIO_STAGE, mode, episodes, start, simulator="mujoco", inputs=inputs
        )
        refuse_faults(report["summary"], f"PD on seeds {start} to {start + episodes - 1}")
        rows += report["episodes"]
        rejected += report["rejected_seeds"]
        log.info(f"flew seeds {start} to {start + episodes - 1}")
    return rows, rejected


def score(successes: int, episodes: int) -> dict[str, Any]:
    low, high = wilson_interval(successes, episodes)
    return {
        "episodes": episodes,
        "successes": successes,
        "success_rate": successes / episodes,
        "ci95": [low, high],
    }


def pd_scores(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """PD's success overall, by obstacle and by variation."""
    obstacles = {}
    for obstacle, variations in obstacle_counts(rows).items():
        totals = [sum(v[key] for v in variations.values()) for key in ("successes", "episodes")]
        obstacles[obstacle] = score(*totals) | {
            "variations": {
                name: score(v["successes"], v["episodes"]) for name, v in variations.items()
            }
        }
    successes = sum(bool(row["success"]) for row in rows)
    return score(successes, len(rows)) | {"obstacles": obstacles}


def catalogue(obstacles_toml: str) -> dict[str, dict[str, Any]]:
    """The obstacle tables of an obstacles.toml's text, by id."""
    tables = tomllib.loads(obstacles_toml)
    return {
        name: table
        for name, table in tables.items()
        if isinstance(table, dict) and "variations" in table
    }


def display_names(obstacles_toml: str) -> dict[str, dict[str, Any]]:
    """The shown name of every obstacle and variation, by id."""
    return {
        obstacle: {
            "name": table["name"],
            "variations": {key: v["name"] for key, v in table["variations"].items()},
        }
        for obstacle, table in catalogue(obstacles_toml).items()
    }


def variations_off(obstacles_toml: str) -> Iterator[tuple[str, str, str]]:
    """Every variation no seed draws, as (obstacle, variation, the setting that says so)."""
    for obstacle, table in catalogue(obstacles_toml).items():
        for name, variation in table["variations"].items():
            settings = (
                (table["enabled"], "its obstacle has enabled = false"),
                (table["chance"] > 0, "its obstacle has chance = 0"),
                (variation["enabled"], "enabled = false"),
                (variation["chance"] > 0, "chance = 0"),
            )
            why = next((reason for switched_on, reason in settings if not switched_on), None)
            if why is not None:
                yield obstacle, name, why


def only_variation(inputs: SimInputs, obstacle: str, variation: str) -> SimInputs:
    """`inputs` with that variation as the only one any seed draws."""
    text = inputs.obstacles_toml
    tables = catalogue(text)
    for name in tables:
        text = set_toml_value(text, f"{name}.enabled", name == obstacle)
    for name in tables[obstacle]["variations"]:
        text = set_toml_value(text, f"{obstacle}.variations.{name}.enabled", name == variation)
    for path in (f"{obstacle}.chance", f"{obstacle}.variations.{variation}.chance"):
        text = set_toml_value(text, path, 1.0)
    return replace(inputs, obstacles_toml=text)


def hit_result(hits: dict[str, Any], obstacle: str, variation: str) -> dict[str, Any]:
    """What a results/obstacle_hits_<car>.json measured of a variation."""
    found = [
        entry
        for entry in hits["variations"]
        if (entry["obstacle"], entry["variation"]) == (obstacle, variation)
    ]
    require(
        len(found) == 1,
        f"{obstacle}/{variation} is not in the {hits['car']} car's hits: throw the cars at the "
        "shapes again (docs/research/hard-hits.md)",
    )
    if not found[0]["solids"]:
        return {"solids": False, "measurement": "no solids, not measured"}
    return {"solids": True, "top_speed_m_s": found[0]["top_speed_m_s"]}


def read_hits() -> dict[str, dict[str, Any]]:
    """Each car's hits file, by car."""
    return {
        car: json.loads((REPO_ROOT / "results" / f"obstacle_hits_{car}.json").read_text())
        for car in CARS
    }


def off_rows(inputs: SimInputs, mode: str, first_seed: int, count: int) -> Iterator[dict[str, Any]]:
    """Each variation that is off, with its hit measurements and PD flown on it alone."""
    hits = read_hits()
    hardest = at_difficulty(inputs, 1.0)
    for obstacle, variation, why in variations_off(inputs.obstacles_toml):
        alone = only_variation(hardest, obstacle, variation)
        rows, rejected = fly_pd(alone, mode, first_seed, min(count, OFF_SEEDS))
        yield {
            "obstacle": obstacle,
            "variation": variation,
            "why": why,
            "hits": {car: hit_result(found, obstacle, variation) for car, found in hits.items()},
            "pd_alone": score(sum(bool(row["success"]) for row in rows), len(rows))
            | {"difficulty": 1.0, "first_seed": first_seed, "rejected_seeds": rejected},
        }


def shown_path(path: Path) -> str:
    """`path` from the repo's root if it is inside it, so a results file names no machine."""
    resolved = path.resolve()
    if resolved.is_relative_to(REPO_ROOT):
        return str(resolved.relative_to(REPO_ROOT))
    return path.name


def scenario_report(
    inputs: SimInputs,
    mode: str,
    counts_path: Path,
    first_seed: int,
    count: int,
    save: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """The report of every band of the count file and every variation that is off. `save`
    gets the report so far after each of them."""
    require_pd_seeds(first_seed, count)
    counts = read_counts(counts_path, inputs, mode)
    begun = time.monotonic()
    report: dict[str, Any] = {
        **simulator_header(inputs, mode),
        "car": inputs.car,
        "mode": mode,
        "controller": "pd",
        "count": {
            "file": shown_path(counts_path),
            "first_seed": counts["first_seed"],
            "seeds_per_band": counts["count_per_band"],
            "git_sha": counts["git_sha"],
            "policy_hash": counts["policy_hash"],
        },
        "pd_first_seed": first_seed,
        "pd_seeds_per_band": count,
        "names": display_names(inputs.obstacles_toml),
        "bands": [],
        "variations_off": [],
    }

    def saved_so_far() -> None:
        report["seconds"] = round(time.monotonic() - begun)
        if save is not None:
            save(report)

    for band in counts["bands"]:
        banded = at_difficulty(inputs, band["difficulty"])
        rows, rejected = fly_pd(banded, mode, first_seed, count)
        kept = ("difficulty", "obstacles_hash", "drawn", "counts", "shares", "unknown_parts")
        report["bands"].append(
            {key: band[key] for key in kept}
            | {"pd": pd_scores(rows) | {"rejected_seeds": rejected}}
        )
        saved_so_far()
    for row in off_rows(inputs, mode, first_seed, count):
        report["variations_off"].append(row)
        saved_so_far()
    return report


def parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--car", choices=tuple(CARS), default="reported")
    parser.add_argument("--mode", choices=MODES, default="realistic")
    parser.add_argument("--counts", type=Path, help="the scenario_count file to report")
    parser.add_argument("--first-seed", type=int, default=PD_SEEDS.start)
    parser.add_argument(
        "--count", type=positive_int, default=len(PD_SEEDS), help="PD seeds in each band"
    )
    parser.add_argument("--out", type=Path, default=REPORT_PATH)
    return parser, parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    parser, args = parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    counts_path = args.counts or count_path(args.mode, args.car, COUNT_FIRST_SEED)
    # A run that fails keeps what it had here.
    partial = args.out.with_name(f"{args.out.name}.partial")
    try:
        report = scenario_report(
            SimInputs.read(args.car),
            args.mode,
            counts_path,
            args.first_seed,
            args.count,
            save=lambda so_far: write(partial, so_far),
        )
        write_result(args.out, report)
        partial.unlink(missing_ok=True)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    except RuntimeError as error:
        sys.exit(f"scenario report failed: {error}")


if __name__ == "__main__":
    main()

"""Counts stage G scenarios per difficulty band (docs/training-setup.md, "Impossible
scenarios"): the share the physical limit rejects before anything flies, and the save
planner's label for each of the rest, after its full search (MuJoCo only).

    python -m ninelives.scenario_count --first-seed <seed> --count <seeds per band>

The bands are `[count] difficulty_bands` of configs/save_planner.toml, each a value of
obstacles.toml's `generator.difficulty`; every band draws the same seeds. Writes
results/save_planner/scenario_count_<mode>_<first seed>.json. Trains nothing.
"""

import argparse
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from ninelives.env import performance_cores
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.save_config import CONFIG_PATH, MODES, PlannerConfig, load_planner_config, require
from ninelives.save_flights import Flyer
from ninelives.save_planner import LABELS, RESULTS_DIR, header, label_start, write, write_result
from ninelives.save_starts import fly_starts
from ninelives.sim_config import SimInputs
from ninelives.toml_edit import set_toml_value
from ninelives.train_config import SCENARIO_STAGE
from ninelives_sim import scenario_verdicts, text_hash

log = logging.getLogger(__name__)

# The most scenarios one run may take, over all its bands: each may need a full search.
MAX_SCENARIOS = 200
COUNTED = ("rejected", *LABELS)


def count_band(
    flyer: Flyer, config: PlannerConfig, difficulty: float, first_seed: int, count: int
) -> dict[str, Any]:
    """The counts of the `count` seeds from `first_seed` as `flyer` draws them."""
    seeds = range(first_seed, first_seed + count)
    verdicts = scenario_verdicts(flyer.config_json, list(seeds))
    rejected = [
        seed for seed, verdict in zip(seeds, verdicts, strict=True) if verdict == "impossible"
    ]
    rows: list[dict[str, Any]] = []
    # With every seed rejected there is nothing to fly.
    if len(rejected) < count:
        for start in fly_starts(flyer, first_seed, count):
            rows.append(label_start(flyer, config.search, start))
            labelled = dict(Counter(row["label"] for row in rows))
            log.info(f"difficulty {difficulty}, seed {start.seed}: {labelled}")
    counts = Counter(row["label"] for row in rows) + Counter(rejected=len(rejected))
    return {
        "difficulty": difficulty,
        "drawn": count,
        "counts": {name: counts[name] for name in COUNTED},
        "shares": {name: counts[name] / count for name in COUNTED},
        "rejected_seeds": rejected,
        "starts": rows,
    }


def count_scenarios(
    config: PlannerConfig,
    inputs: SimInputs,
    mode: str,
    policy_json: str,
    threads: int,
    first_seed: int,
    count: int,
    save: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """The report of every difficulty band. `save` gets the report of the bands counted so
    far after each one."""
    bands = config.difficulty_bands
    require(first_seed >= 0 and count >= 1, "--first-seed >= 0 and --count >= 1")
    require(
        count * len(bands) <= MAX_SCENARIOS,
        f"{count} seeds in each of {len(bands)} bands is more than the {MAX_SCENARIOS} "
        "scenarios one run may search",
    )
    begun = time.monotonic()
    report = {
        **header(Flyer(SCENARIO_STAGE, mode, policy_json, threads, inputs)),
        "first_seed": first_seed,
        "count_per_band": count,
        "search": asdict(config.search),
        "bands": [],
    }
    for difficulty in bands:
        text = set_toml_value(inputs.obstacles_toml, "generator.difficulty", difficulty)
        banded = replace(inputs, obstacles_toml=text)
        flyer = Flyer(SCENARIO_STAGE, mode, policy_json, threads, banded)
        band = count_band(flyer, config, difficulty, first_seed, count)
        report["bands"].append({"obstacles_hash": text_hash([text])} | band)
        report["seconds"] = round(time.monotonic() - begun)
        log.info(f"difficulty {difficulty}: {band['counts']}")
        if save is not None:
            save(report)
    return report


def parse_args(argv: list[str] | None) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--first-seed", type=int, required=True)
    parser.add_argument("--count", type=int, required=True, help="seeds in each band")
    parser.add_argument("--mode", choices=MODES, default="realistic")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH, help="for ai, hybrid")
    parser.add_argument("--threads", type=int, default=performance_cores())
    parser.add_argument("--out", type=Path)
    return parser, parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    parser, args = parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    name = f"scenario_count_{args.mode}_{args.first_seed}.json"
    out = args.out or RESULTS_DIR / name
    # A run that fails keeps the bands it had here.
    partial = out.with_name(f"{out.name}.partial")
    try:
        require(args.threads >= 1, "--threads must be at least 1")
        report = count_scenarios(
            load_planner_config(args.config),
            SimInputs.read(),
            args.mode,
            args.policy.read_text(),
            args.threads,
            args.first_seed,
            args.count,
            save=lambda so_far: write(partial, so_far),
        )
        write_result(out, report)
        partial.unlink(missing_ok=True)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    except RuntimeError as error:
        sys.exit(f"scenario count failed: {error}")


if __name__ == "__main__":
    main()

"""Which bad starts can be saved at all (docs/EXPERIMENTS.md, "Which bad starts can be
saved"). The planner knows the full state and searches offline for thruster commands that
land the car within nozzle, valve and air limits, on MuJoCo.

    python -m ninelives.save_planner tries
    python -m ninelives.save_planner compare
    python -m ninelives.save_planner label --sample roll_flip
    python -m ninelives.save_planner label --stage A --mode arcade --first-seed 0 --count 100
    python -m ninelives.save_planner replay results/save_planner/roll_flip.json

Every start is labelled "savable" (PD, the AI, the Hybrid or a search landed it, and the
same commands land it again), "impossible" (the physical limit of `save_limit` rules it
out) or "unknown" (neither: no landing found proves nothing).

`configs/save_planner.toml` holds the settings and the named samples. `tries` and `compare`
are how the search was chosen. Trains nothing.
"""

import argparse
import json
import logging
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np

from ninelives.charts import save_tries_svg
from ninelives.env import performance_cores
from ninelives.mujoco_batch import mujoco_provenance
from ninelives.provenance import provenance
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.save_config import (
    CONFIG_PATH,
    CONTROLLERS,
    MODES,
    PlannerConfig,
    Sample,
    SearchSettings,
    load_planner_config,
    require,
)
from ninelives.save_flights import NOZZLES, Flyer
from ninelives.save_limit import is_impossible
from ninelives.save_search import Shape, search_start
from ninelives.save_starts import Start, starts_from
from ninelives.save_study import run_compare, run_tries
from ninelives.sim_config import REPO_ROOT
from ninelives.train_config import STAGE_NAMES

log = logging.getLogger(__name__)

RESULTS_DIR = REPO_ROOT / "results" / "save_planner"
CHART_PATH = REPO_ROOT / "docs" / "images" / "save-planner-tries.svg"
LABELS = ("savable", "impossible", "unknown")
# What a replay needs to be the simulator the labels were made on.
SAME_SIMULATOR = (
    "physics_hash",
    "controller_config_hash",
    "policy_hash",
    "mujoco_version",
    "car_model_hash",
)


def label_start(flyer: Flyer, search: SearchSettings, start: Start) -> dict[str, Any]:
    """One start's row: its label and what landed it."""
    probe = flyer.probe(start.seed)
    ruled_out = probe.state is not None and is_impossible(flyer.limits, probe.state)
    landed, failures = [], 0
    for name, table in start.landings.items():
        if flyer.lands_again(start.seed, table):
            landed.append(name)
        else:
            failures += 1
    row = {"seed": start.seed, "preset": start.preset, "controllers": landed, "search": None}
    tries = 0
    if not landed and not ruled_out:
        guesses = [start.guesses[name] for name in search.guesses]
        result = search_start(
            flyer,
            search,
            search.method,
            start.seed,
            guesses,
            probe.release_step,
            search.tries_per_start,
        )
        tries, failures = result.tries, failures + result.replay_failures
        if result.found is not None:
            row["search"] = {
                "guess": result.found.guess,
                "window_start": result.found.window_start,
                "knots": result.found.knots.tolist(),
            }
            # The table rebuilt from the row must land it too, not only the one searched.
            require_replay(flyer, search, start.seed, row["search"])
    savable = bool(landed) or row["search"] is not None
    if ruled_out and savable:
        raise RuntimeError(
            f"seed {start.seed} was landed, yet the physical limit rules it out: the limit "
            "or one of its assumptions is wrong"
        )
    label = "savable" if savable else "impossible" if ruled_out else "unknown"
    return row | {"label": label, "tries": tries, "replay_failures": failures}


def found_table(
    flyer: Flyer, search: SearchSettings, seed: int, found: dict[str, Any]
) -> np.ndarray:
    """The throttle table of a landing a search found, rebuilt from its row."""
    if found["guess"] == "none":
        guess = np.zeros((flyer.control_steps, NOZZLES), np.float32)
    else:
        _, tables = flyer.controller(found["guess"], seed, 1)
        guess = tables[0]
    shape = Shape.of(search.method, search, flyer.stage)
    knots = np.array(found["knots"])[None]
    return shape.tables(guess, found["window_start"], knots)[0]


def require_replay(flyer: Flyer, search: SearchSettings, seed: int, found: dict[str, Any]) -> None:
    if not flyer.lands_again(seed, found_table(flyer, search, seed, found)):
        raise RuntimeError(f"seed {seed}: the saved landing does not land again")


def header(flyer: Flyer) -> dict[str, Any]:
    """What a result was made with. Read before flying: the files may change under a run."""
    return {
        **provenance(flyer.config_json, flyer.policy_json),
        **mujoco_provenance(),
        "stage": flyer.stage,
        "mode": flyer.mode,
    }


def label_sample(
    flyer: Flyer,
    search: SearchSettings,
    sample: Sample,
    save: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """The labels of every start of `sample`, and what each controller landed. `save` gets
    the report of the starts labelled so far after each one."""
    begun = time.monotonic()
    made_with = header(flyer)
    starts = [
        start
        for start in starts_from(flyer, sample.first_seed, sample.count)
        if sample.preset is None or start.preset == sample.preset
    ]
    if sample.expected is not None and len(starts) != sample.expected:
        raise RuntimeError(
            f"the sample should hold {sample.expected} starts, but holds {len(starts)}"
        )
    rows: list[dict[str, Any]] = []
    for number, start in enumerate(starts, start=1):
        rows.append(label_start(flyer, search, start))
        counts = Counter(row["label"] for row in rows)
        log.info(f"{number}/{len(starts)} seed {start.seed}: {dict(counts)}")
        if save is not None:
            save(label_report(made_with, sample, search, rows, begun))
    return label_report(made_with, sample, search, rows, begun)


def label_report(
    made_with: dict[str, Any],
    sample: Sample,
    search: SearchSettings,
    rows: list[dict[str, Any]],
    begun: float,
) -> dict[str, Any]:
    counts = Counter(row["label"] for row in rows)
    return {
        **made_with,
        "sample": asdict(sample),
        "search": asdict(search),
        "labels": {label: counts[label] for label in LABELS},
        "controllers": {
            name: sum(name in row["controllers"] for row in rows) for name in CONTROLLERS
        },
        "replay_failures": sum(row["replay_failures"] for row in rows),
        "seconds": round(time.monotonic() - begun),
        "starts": list(rows),
    }


def replay(flyer: Flyer, report: dict[str, Any]) -> int:
    """Flies every savable start of a label file again; how many landed. Refuses a file
    made on another simulator."""
    now = header(flyer)
    changed = [key for key in SAME_SIMULATOR if now[key] != report[key]]
    require(not changed, f"the labels were made with another {', '.join(changed)}")
    search = SearchSettings(**report["search"])
    landed = 0
    for row in report["starts"]:
        if row["label"] != "savable":
            continue
        if row["controllers"]:
            _, tables = flyer.controller(row["controllers"][0], row["seed"], 1)
            table = tables[0]
        else:
            table = found_table(flyer, search, row["seed"], row["search"])
        if flyer.lands_again(row["seed"], table):
            landed += 1
        else:
            log.warning(f"seed {row['seed']} did not land again")
    return landed


def sample_of(args: argparse.Namespace, config: PlannerConfig) -> Sample:
    """The named sample, or the one the flags describe."""
    flags = (args.stage, args.mode, args.first_seed, args.count)
    if args.sample is not None:
        require(all(flag is None for flag in (*flags, args.preset)), "give --sample or flags")
        require(args.sample in config.samples, f"there is no sample {args.sample!r}")
        return config.samples[args.sample]
    require(
        all(flag is not None for flag in flags),
        "label needs --sample, or --stage, --mode, --first-seed and --count",
    )
    require(args.first_seed >= 0 and args.count >= 1, "--first-seed >= 0 and --count >= 1")
    return Sample(args.stage, args.mode, args.first_seed, args.count, args.preset)


def write(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1) + "\n")


def write_result(path: Path, report: dict[str, Any]) -> None:
    write(path, report)
    log.info(f"wrote {path}")


def run_label(args: argparse.Namespace, config: PlannerConfig, policy_json: str) -> None:
    sample = sample_of(args, config)
    name = args.sample or f"{sample.stage}_{sample.mode}_{sample.first_seed}"
    flyer = Flyer(sample.stage, sample.mode, policy_json, args.threads)
    out = args.out or RESULTS_DIR / f"{name}.json"
    # A run that fails keeps the rows it had here.
    partial = out.with_name(f"{out.name}.partial")
    report = label_sample(flyer, config.search, sample, save=lambda so_far: write(partial, so_far))
    write_result(out, report)
    partial.unlink(missing_ok=True)


def run_study(args: argparse.Namespace, config: PlannerConfig, policy_json: str) -> None:
    study = config.study
    flyer = Flyer(study.stage, study.mode, policy_json, args.threads)
    made_with = header(flyer) | {"study": asdict(study), "search": asdict(config.search)}
    begun = time.monotonic()
    result = (run_tries if args.command == "tries" else run_compare)(flyer, config)
    result["seconds"] = round(time.monotonic() - begun)
    name = "tries.json" if args.command == "tries" else "comparison.json"
    write_result(args.out or RESULTS_DIR / name, made_with | result)
    if args.command == "tries":
        args.chart.parent.mkdir(parents=True, exist_ok=True)
        args.chart.write_text(save_tries_svg(result) + "\n")


def run_replay(args: argparse.Namespace, policy_json: str) -> None:
    for path in args.files:
        report = json.loads(path.read_text())
        flyer = Flyer(report["stage"], report["mode"], policy_json, args.threads)
        landed, savable = replay(flyer, report), report["labels"]["savable"]
        log.info(f"{path}: {landed} of {savable} savable starts landed again")
        if landed != savable:
            raise RuntimeError(f"{path}: {savable - landed} landings did not replay")


def parse_args(
    argv: list[str] | None,
) -> tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH, help="for ai, hybrid")
    parser.add_argument(
        "--threads",
        type=int,
        default=performance_cores(),
        help="simulator threads; 1 is faster when other work keeps the cores busy",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    tries = commands.add_parser("tries", help="landings against tries, for both searches")
    tries.add_argument("--out", type=Path)
    tries.add_argument("--chart", type=Path, default=CHART_PATH)
    commands.add_parser("compare", help="the two searches on the same starts").add_argument(
        "--out", type=Path
    )
    label = commands.add_parser("label", help="label a sample of starts")
    label.add_argument("--sample", help="a [samples] entry of the config")
    label.add_argument("--stage", choices=STAGE_NAMES)
    label.add_argument("--mode", choices=MODES)
    label.add_argument("--first-seed", type=int)
    label.add_argument("--count", type=int, help="how many seeds")
    label.add_argument("--preset", help="keep only the starts with this preset")
    label.add_argument("--out", type=Path)
    again = commands.add_parser("replay", help="fly a label file's landings again")
    again.add_argument("files", type=Path, nargs="+")
    return parser, parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    parser, args = parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        require(args.threads >= 1, "--threads must be at least 1")
        config = load_planner_config(args.config)
        policy_json = args.policy.read_text()
        if args.command == "label":
            run_label(args, config, policy_json)
        elif args.command == "replay":
            run_replay(args, policy_json)
        else:
            run_study(args, config, policy_json)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    except RuntimeError as error:
        sys.exit(f"save planner failed: {error}")


if __name__ == "__main__":
    main()

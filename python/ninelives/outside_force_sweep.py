"""How PD and the shipped Hybrid fare as wind and shoves get stronger.

    python -m ninelives.outside_force_sweep

Flies every point of `configs/outside_force_sweep.toml` on MuJoCo, on the same seeds for
every point: each stage with no outside force, then each strength above 0 with wind only,
shoves only and both. No controller is told about the forces. Writes
`results/outside_forces.json` and draws `docs/images/outside-forces.svg`. Trains nothing.
"""

import argparse
import json
import logging
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ninelives.charts import outside_forces_svg
from ninelives.env import performance_cores
from ninelives.mujoco_batch import mujoco_provenance, run_mujoco_eval
from ninelives.provenance import provenance
from ninelives.robustness_sweep import check_keys, point, require
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT, OutsideForces, load_sim_config
from ninelives.train_config import STAGE_NAMES

log = logging.getLogger(__name__)

SWEEP_PATH = CONFIGS_DIR / "outside_force_sweep.toml"
RESULTS_PATH = REPO_ROOT / "results" / "outside_forces.json"
CHART_PATH = REPO_ROOT / "docs" / "images" / "outside-forces.svg"
CONTROLLERS = ("pd", "hybrid")
# Each kind of force as (wind, shoves).
KINDS = {"wind": (True, False), "shoves": (False, True), "both": (True, True)}
# The point with no outside force is the same for every kind, so it is flown once.
NONE = "none"
NAME = "outside force sweep config"


@dataclass(frozen=True)
class SweepConfig:
    """`configs/outside_force_sweep.toml`, checked."""

    mode: str
    stages: list[str]
    strengths: list[float]
    episodes: int
    first_seed: int


# Flies one controller on one stage under one setting and returns the eval summary.
Fly = Callable[[str, str, OutsideForces], dict[str, float]]


def load_sweep_config(path: Path = SWEEP_PATH) -> SweepConfig:
    """The sweep's settings; an error names what is wrong."""
    with path.open("rb") as file:
        table = tomllib.load(file)
    check_keys(table, set(SweepConfig.__dataclass_fields__), "the file", NAME)
    config = SweepConfig(**table)
    require(config.mode in ("realistic", "arcade"), f"unknown mode {config.mode!r}", NAME)
    require(
        isinstance(config.stages, list)
        and bool(config.stages)
        and set(config.stages) <= set(STAGE_NAMES),
        f"stages must be among {STAGE_NAMES}",
        NAME,
    )
    check_strengths(config.strengths)
    require(
        type(config.episodes) is int and config.episodes >= 1,
        "episodes must be a whole number of at least 1",
        NAME,
    )
    require(
        type(config.first_seed) is int and config.first_seed >= 0,
        "first_seed must be a whole number, zero or more",
        NAME,
    )
    return config


def check_strengths(strengths: list[float]) -> None:
    require(
        isinstance(strengths, list) and all(type(s) in (int, float) for s in strengths),
        "strengths must be a list of numbers",
        NAME,
    )
    rising = all(low < high for low, high in zip(strengths, strengths[1:], strict=False))
    require(
        len(strengths) > 1 and strengths[0] == 0 and strengths[-1] <= 1 and rising,
        "strengths must rise from 0 to at most 1",
        NAME,
    )


def settings(config: SweepConfig) -> Iterator[tuple[str, float, OutsideForces]]:
    """Every point of one stage and controller as (kind, strength, setting)."""
    yield NONE, 0.0, OutsideForces(0.0)
    for kind, (wind, shoves) in KINDS.items():
        for strength in config.strengths[1:]:
            yield kind, strength, OutsideForces(strength, wind, shoves)


def run_sweep(config: SweepConfig, fly: Fly) -> list[dict[str, Any]]:
    """Every point for every stage and controller."""
    points = []
    for stage in config.stages:
        for controller in CONTROLLERS:
            for kind, strength, forces in settings(config):
                summary = fly(stage, controller, forces)
                points.append(point(stage, controller, kind, strength, summary))
                log.info(
                    f"stage {stage} {controller} {kind} {strength:g}: {summary['success_rate']:.1%}"
                )
    return points


def sweep_report(config: SweepConfig, policy_json: str, fly: Fly) -> dict[str, Any]:
    """The results file: settings, provenance and every point."""
    # Read before flying: the run takes a long time, and the files may change under it.
    header = {**provenance(load_sim_config(config.mode), policy_json), **mujoco_provenance()}
    return {**header, "config": asdict(config), "points": run_sweep(config, fly)}


def mujoco_fly(config: SweepConfig, policy_json: str) -> Fly:
    """Flies a point on MuJoCo with the config's seeds."""

    def fly(stage: str, controller: str, forces: OutsideForces) -> dict[str, float]:
        sim_config = load_sim_config(config.mode, stage, outside_forces=forces)
        text = run_mujoco_eval(
            controller,
            sim_config,
            config.episodes,
            config.first_seed,
            None if controller == "pd" else policy_json,
            threads=min(performance_cores(), config.episodes),
        )
        return json.loads(text)["summary"]

    return fly


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", type=Path, default=SWEEP_PATH)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH, help="for hybrid")
    parser.add_argument("--out", type=Path, default=RESULTS_PATH)
    parser.add_argument("--chart", type=Path, default=CHART_PATH)
    args = parser.parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        config = load_sweep_config(args.config)
        policy_json = args.policy.read_text()
        report = sweep_report(config, policy_json, mujoco_fly(config, policy_json))
    except (ValueError, OSError) as error:
        # A bad config or policy file, or a broken car.
        parser.error(str(error))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1) + "\n")
    args.chart.parent.mkdir(parents=True, exist_ok=True)
    args.chart.write_text(outside_forces_svg(report) + "\n")
    log.info(f"wrote {args.out} and {args.chart}")


if __name__ == "__main__":
    main()

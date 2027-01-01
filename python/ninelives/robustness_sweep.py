"""Where PD, the shipped AI and the Hybrid start to fail as one thing about the car changes.

    python -m ninelives.robustness_sweep

Flies every point of `configs/robustness.toml` on MuJoCo (stages A and B): the car with
one fixed delay, mass, tyre grip or stuck nozzle and everything else plain, on the same
seeds for every point. No controller is told about the change, except that under any
delay PD gets no valve state and falls back to its plain allocation, so its first delay
step mixes two effects. Writes `results/robustness_sweep.json` and draws
`docs/images/robustness-sweep.svg`. Trains nothing.
"""

import argparse
import json
import logging
import math
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ninelives.charts import robustness_svg
from ninelives.compare import wilson_interval
from ninelives.env import performance_cores
from ninelives.mujoco_batch import mujoco_provenance, refuse_faults, run_mujoco_eval
from ninelives.provenance import provenance
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT, load_sim_config
from ninelives_sim import nozzle_names

log = logging.getLogger(__name__)

SWEEP_PATH = CONFIGS_DIR / "robustness.toml"
RESULTS_PATH = REPO_ROOT / "results" / "robustness_sweep.json"
CHART_PATH = REPO_ROOT / "docs" / "images" / "robustness-sweep.svg"
CONTROLLERS = ("pd", "ai", "hybrid")
STAGES = ("A", "B")
STUCK = "stuck_nozzle"


@dataclass(frozen=True)
class Axis:
    """One thing the sweep changes: its list in the config, the sim config's name for the
    change and the plain car's value."""

    key: str
    change: str
    plain: float


AXES = (
    Axis("delay_control_steps", "delay_steps", 0),
    Axis("mass_factor", "mass_factor", 1.0),
    Axis("tyre_grip_factor", "tyre_grip_factor", 1.0),
)


@dataclass(frozen=True)
class SweepConfig:
    """`configs/robustness.toml`, checked."""

    mode: str
    stages: list[str]
    episodes: int
    first_seed: int
    fail_drop_points: float
    values: dict[str, list[float]]
    stuck_nozzles: list[str]


# Flies one controller on one stage with one change (None: the plain car) and returns the
# eval summary.
Fly = Callable[[str, str, dict[str, Any] | None], dict[str, float]]


def require(passed: bool, problem: str, config: str = "robustness sweep config") -> None:
    if not passed:
        raise ValueError(f"{config}: {problem}")


def check_keys(
    table: dict[str, Any], wanted: set[str], where: str, config: str = "robustness sweep config"
) -> None:
    missing, unknown = wanted - set(table), set(table) - wanted
    require(not missing, f"{where} lacks {sorted(missing)}", config)
    require(not unknown, f"{where} has unknown settings {sorted(unknown)}", config)


def check_values(axis: Axis, values: object) -> None:
    require(isinstance(values, list) and values, f"sweep.{axis.key} must be a list of values")
    numbers = all(isinstance(v, int | float) and math.isfinite(v) for v in values)
    require(numbers, f"sweep.{axis.key} must hold finite numbers")
    require(
        all(low < high for low, high in zip(values, values[1:], strict=False)),
        f"sweep.{axis.key} must be in rising order",
    )
    require(axis.plain in values, f"sweep.{axis.key} must hold the plain value {axis.plain}")


def load_sweep_config(path: Path = SWEEP_PATH) -> SweepConfig:
    """The sweep's settings; an error names what is wrong. The values themselves are
    checked again by the simulator."""
    with path.open("rb") as file:
        table = tomllib.load(file)
    fields = {"mode", "stages", "episodes", "first_seed", "fail_drop_points", "sweep"}
    check_keys(table, fields, "the file")
    sweep = table.pop("sweep")
    check_keys(sweep, {axis.key for axis in AXES} | {"stuck_nozzles"}, "[sweep]")
    for axis in AXES:
        check_values(axis, sweep[axis.key])
    config = SweepConfig(
        **table,
        values={axis.key: sweep[axis.key] for axis in AXES},
        stuck_nozzles=sweep["stuck_nozzles"],
    )
    require(config.mode in ("realistic", "arcade"), f"unknown mode {config.mode!r}")
    require(
        bool(config.stages) and set(config.stages) <= set(STAGES),
        f"stages must be among {STAGES}",
    )
    require(config.episodes >= 1, "episodes must be at least 1")
    require(config.first_seed >= 0, "first_seed must be zero or more")
    require(config.fail_drop_points > 0, "fail_drop_points must be above zero")
    unknown = set(config.stuck_nozzles) - set(nozzle_names())
    require(not unknown, f"there is no nozzle {sorted(unknown)}")
    return config


def changes(config: SweepConfig) -> Iterator[tuple[str, float | str, dict[str, Any] | None]]:
    """Every point as (what changes, its value, the sim config's change), the plain car
    once first. A point at an axis' plain value is that plain car."""
    yield "plain", 0, None
    for axis in AXES:
        for value in config.values[axis.key]:
            if value != axis.plain:
                yield axis.key, value, {axis.change: value}
    for name in config.stuck_nozzles:
        yield STUCK, name, {STUCK: name}


def point(
    stage: str, controller: str, axis: str, value: float | str, summary: dict[str, float]
) -> dict[str, Any]:
    refuse_faults(summary, f"stage {stage} {controller} {axis}={value}")
    episodes = int(summary["episodes"])
    rate = summary["success_rate"]
    low, high = wilson_interval(round(rate * episodes), episodes)
    return {
        "stage": stage,
        "controller": controller,
        "axis": axis,
        "value": value,
        "episodes": episodes,
        "success_rate": rate,
        "success_low": low,
        "success_high": high,
        "crash_rate": summary["crash_rate"],
    }


def first_failure(
    plain_rate: float, outwards: list[tuple[float, float]], drop_points: float
) -> float | None:
    """The first value of `outwards` ((value, success rate), nearest the plain car first)
    that is at least `drop_points` percentage points below `plain_rate`."""
    for value, rate in outwards:
        # Rounded so that a drop of exactly the limit counts, whatever the float rounding.
        if round(100 * (plain_rate - rate), 6) >= drop_points:
            return value
    return None


def failures(config: SweepConfig, points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per stage and controller: where each side of each axis starts to fail (None: it did
    not within the values tried), and the stuck nozzles that make it fail."""
    rate = {(p["stage"], p["controller"], p["axis"], p["value"]): p["success_rate"] for p in points}
    found = []
    for stage in config.stages:
        for controller in CONTROLLERS:
            plain = rate[(stage, controller, "plain", 0)]
            row = {"stage": stage, "controller": controller, "plain_success_rate": plain}
            for axis in AXES:
                values = config.values[axis.key]
                sides = {
                    "below": [v for v in reversed(values) if v < axis.plain],
                    "above": [v for v in values if v > axis.plain],
                }
                for side, outwards in sides.items():
                    if not outwards:
                        continue
                    rates = [(v, rate[(stage, controller, axis.key, v)]) for v in outwards]
                    found.append(
                        row
                        | {
                            "axis": axis.key,
                            "side": side,
                            "fails_at": first_failure(plain, rates, config.fail_drop_points),
                        }
                    )
            stuck = [
                name
                for name in config.stuck_nozzles
                if first_failure(
                    plain,
                    [(name, rate[(stage, controller, STUCK, name)])],
                    config.fail_drop_points,
                )
            ]
            found.append(row | {"axis": STUCK, "fails_with": stuck})
    return found


def mujoco_fly(config: SweepConfig, policy_json: str) -> Fly:
    """Flies a point on MuJoCo with the config's seeds."""

    def fly(stage: str, controller: str, change: dict[str, Any] | None) -> dict[str, float]:
        sim_config = load_sim_config(config.mode, stage, change=change)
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


def run_sweep(config: SweepConfig, fly: Fly) -> list[dict[str, Any]]:
    """Every point for every stage and controller."""
    points = []
    for stage in config.stages:
        for controller in CONTROLLERS:
            for axis, value, change in changes(config):
                summary = fly(stage, controller, change)
                points.append(point(stage, controller, axis, value, summary))
                log.info(
                    f"stage {stage} {controller} {axis}={value}: {summary['success_rate']:.1%}"
                )
    return points


def sweep_report(config: SweepConfig, policy_json: str, fly: Fly) -> dict[str, Any]:
    """The results file: settings, provenance, every point and where each starts to fail."""
    # Read before flying: the run takes minutes, and the files may change under it.
    header = {**provenance(load_sim_config(config.mode), policy_json), **mujoco_provenance()}
    points = run_sweep(config, fly)
    return {
        **header,
        "config": asdict(config),
        "points": points,
        "failures": failures(config, points),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=SWEEP_PATH)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH, help="for ai, hybrid")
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
        # A bad config or policy file, a change the simulator refuses, or a broken car.
        parser.error(str(error))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=1) + "\n")
    args.chart.parent.mkdir(parents=True, exist_ok=True)
    args.chart.write_text(robustness_svg(report) + "\n")
    log.info(f"wrote {args.out} and {args.chart}")


if __name__ == "__main__":
    main()

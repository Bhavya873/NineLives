"""Fixed-seed evaluation of Off, PD or the trained AI (SPEC §10).

    python -m ninelives.eval --controller ai --stage A --mode realistic --episodes 1000 --seed 0
    ... --dr   # with domain randomization (SPEC §9.8); off by default
    ... --simulator mujoco --out results/mujoco   # on MuJoCo (ADR-004)
    ... --simulator mujoco --outside-forces 0.5   # wind and shoves (scenarios.toml)

With `--simulator mujoco --dr` the episodes draw the same cars and wind levels as Rapier's,
but the gusts come from the C++ generator.

`--car reported` flies the car built from published figures (docs/reported-car.md), on
MuJoCo only; its files are named `..._reported.*`. With `--air pressure` its gas has
weight and its thrust falls as the tank empties; the files end in `_pressure_air`.

`--outside-forces <0 to 1>` (MuJoCo only) replaces the strength in scenarios.toml's
`[outside_forces]`, with `--no-wind` and `--no-shoves` to switch one off. Above 0 the
report names the setting and its files end in `_outside<strength>`.

Episodes run in Rust (`ninelives_sim.run_eval`, the same code as the Rust eval runner),
so the numbers match it exactly; with `--simulator mujoco` the same rules and controllers
fly cars MuJoCo moves (`ninelives.mujoco_batch`).
Writes `results/eval_<controller>_<stage>_<mode>.json` (summary plus one row per episode)
and a `.csv` of the rows; `--out <dir>` writes there instead. Every report also carries
`physics_hash`, `controller_config_hash`, `policy_hash` (None without a policy) and
`git_sha`, so a result can be matched to the settings it ran on. A MuJoCo report also carries
`physics_fingerprint` (`ninelives.physics_fingerprint`), which sees the simulator's code.
Its summary also counts the rare `situations` runs met, and `run_facts` says which each run
met, when it landed and how fast it hit (docs/run-analysis.md).

On MuJoCo, `--record all|failed|changed|<seeds>` also writes each chosen run as an MCAP
file (docs/recording.md) in `--record-dir`; "changed" needs `--baseline <report.json>`.
"""

import argparse
import csv
import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ninelives import fingerprint
from ninelives.env import performance_cores
from ninelives.mujoco_batch import mujoco_provenance, run_mujoco_eval
from ninelives.physics_fingerprint import cached_physics_fingerprint
from ninelives.provenance import provenance
from ninelives.recording import RecordRequest, RunRecording, parse_choice
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.run_storage import load_storage
from ninelives.sim_config import (
    AIR_MODELS,
    CARS,
    DEFAULT_AIR,
    DEFAULT_CAR,
    REPO_ROOT,
    SIMULATORS,
    OutsideForces,
    SimInputs,
    car_files,
    load_sim_config,
    scenarios_text,
)
from ninelives.train_config import STAGE_NAMES
from ninelives_sim import run_eval

log = logging.getLogger(__name__)

RESULTS_DIR = REPO_ROOT / "results"


def evaluate(
    controller: str,
    stage: str,
    mode: str,
    episodes: int,
    first_seed: int,
    policy: Path = DEFAULT_POLICY_PATH,
    randomize: bool = False,
    randomize_mode: bool = True,
    policy_json: str | None = None,
    widened: bool = True,
    simulator: str = "rapier",
    record: RecordRequest | None = None,
    car: str = DEFAULT_CAR,
    inputs: SimInputs | None = None,
    boost: bool = False,
    outside_forces: OutsideForces | None = None,
    air: str = DEFAULT_AIR,
) -> dict[str, Any]:
    """The eval report: settings, the SPEC §10 summary and every episode's row. `policy` is the
    exported policy file the AI and Hybrid controllers load; `randomize` gives every episode
    its own randomized car and world (SPEC §9.8); with `randomize_mode=False` the mode stays
    `mode`'s preset (a per-mode policy). `policy_json` (the exported text) replaces the
    file, e.g. for a checkpoint in training; `widened=False` runs the Stage A and F draws as
    they were before scenarios.toml's `[widening]`. Every row also has `preset`, `strength`
    and `spin_axis` (null where a stage has none). A `simulator="mujoco"` report also names
    it, MuJoCo's version, the car model and the physics fingerprint of this car; its
    randomized episodes' gusts differ from Rapier's.
    `record` (MuJoCo only) writes the runs it chooses; the report is the same. A
    `car` other than the default (`sim_config.CARS`) is named in the report; it flies on
    MuJoCo only. `inputs` (a training setup's car and texts) is flown instead of `car`'s
    files. `boost` (MuJoCo only) holds the Boost button on every car for its whole
    episode; the report names it. `outside_forces` (MuJoCo only) replaces the scenarios'
    setting; above strength 0 the report names it. `air` (`sim_config.AIR_MODELS`) other
    than the default is named in the report and changes its `physics_hash`."""
    if simulator not in SIMULATORS:
        raise ValueError(f"simulator must be one of {SIMULATORS}, not {simulator!r}")
    if record is not None and simulator != "mujoco":
        raise ValueError('only simulator "mujoco" records runs')
    if boost and simulator != "mujoco":
        raise ValueError('only simulator "mujoco" holds Boost')
    if inputs is not None and car not in (DEFAULT_CAR, inputs.car):
        raise ValueError(f"car {car!r} was asked for, but the inputs are of {inputs.car!r}")
    if inputs is not None and air not in (DEFAULT_AIR, inputs.air):
        raise ValueError(f"air {air!r} was asked for, but the inputs have {inputs.air!r}")
    car = car if inputs is None else inputs.car
    check_car(car, simulator)
    inputs = inputs or SimInputs.read(car, air)
    if policy_json is None and controller in ("ai", "hybrid"):
        policy_json = policy.read_text()
    config = load_sim_config(
        mode,
        stage,
        randomize,
        randomize_mode=randomize_mode,
        widened=widened,
        inputs=inputs,
        outside_forces=outside_forces,
    )
    forces = OutsideForces.of(json.loads(config)["scenarios_toml"])
    header = {
        "controller": controller,
        "stage": stage,
        "mode": mode,
        "first_seed": first_seed,
        "randomized": randomize,
        "widened": widened,
        **({} if car == DEFAULT_CAR else {"car": car}),
        **({} if inputs.air == DEFAULT_AIR else {"air": inputs.air}),
        **({"boost": True} if boost else {}),
        **({"outside_forces": asdict(forces)} if forces.strength > 0 else {}),
        **provenance(config, policy_json),
        **(_mujoco_header(config, inputs.urdf) if simulator == "mujoco" else {}),
    }
    args = (controller, config, episodes, first_seed, policy_json)
    if simulator == "mujoco":
        recording = None
        if record is not None:
            seeds = range(first_seed, first_seed + episodes)
            scenarios_toml = json.loads(config)["scenarios_toml"]
            recording = RunRecording(record, header, scenarios_toml, seeds, randomize_mode)
        threads = min(performance_cores(), episodes)
        text = run_mujoco_eval(
            *args, threads=threads, recording=recording, urdf=inputs.urdf, boost=boost
        )
    else:
        text = run_eval(*args)
    # A MuJoCo report also has `run_facts`.
    return {**header, **json.loads(text)}


def _mujoco_header(config_json: str, urdf: str) -> dict[str, Any]:
    """What a MuJoCo report says about its simulator."""
    return {
        **mujoco_provenance(urdf),
        fingerprint.KEY: cached_physics_fingerprint(config_json, urdf).to_dict(),
    }


def check_car(car: str, simulator: str) -> None:
    """Refuses an unknown car, and a simulator it does not fly on."""
    car_files(car)
    if car != DEFAULT_CAR and simulator != "mujoco":
        raise ValueError(f'car {car!r} flies on simulator "mujoco" only')


def run_name(
    controller: str,
    stage: str,
    mode: str,
    randomized: bool,
    car: str,
    boost: bool,
    forces: OutsideForces | None = None,
    air: str = DEFAULT_AIR,
) -> str:
    """What an eval's result files and recordings are named after."""
    name = f"{controller}_{stage}_{mode}"
    if randomized:
        name += "_dr"
    if car != DEFAULT_CAR:
        name += f"_{car}"
    if air != DEFAULT_AIR:
        name += f"_{air}_air"
    if boost:
        name += "_boost"
    if forces is not None and forces.strength > 0:
        name += f"_outside{forces.strength:g}"
        name += "" if forces.wind else "_no_wind"
        name += "" if forces.shoves else "_no_shoves"
    return name


def write_report(report: dict[str, Any], results_dir: Path = RESULTS_DIR) -> Path:
    """Writes the report's .json and .csv; returns the .json path."""
    results_dir.mkdir(parents=True, exist_ok=True)
    name = run_name(
        report["controller"],
        report["stage"],
        report["mode"],
        report["randomized"],
        report.get("car", DEFAULT_CAR),
        report.get("boost", False),
        OutsideForces(**report.get("outside_forces", {})),
        report.get("air", DEFAULT_AIR),
    )
    stem = f"eval_{name}"
    json_path = results_dir / f"{stem}.json"
    # Compact: 1000 rows pretty-printed would be several hundred KB.
    json_path.write_text(json.dumps(report, separators=(",", ":")))
    rows = report["episodes"]
    with (results_dir / f"{stem}.csv").open("w", newline="") as file:
        # Some keys are in some rows only, such as `simulator_fault`.
        fields = list(dict.fromkeys(key for row in rows for key in row))
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    return json_path


def positive_int(text: str) -> int:
    """An argparse type: a whole number of at least 1."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, not {value}")
    return value


def outside_forces_request(args: argparse.Namespace) -> OutsideForces | None:
    """The outside forces the command line asks for; None leaves scenarios.toml's."""
    switched_off = args.no_wind or args.no_shoves
    if switched_off and not args.outside_forces:
        raise ValueError("--no-wind and --no-shoves need --outside-forces above 0")
    if args.outside_forces is None:
        return None
    return OutsideForces(args.outside_forces, not args.no_wind, not args.no_shoves)


def record_request(args: argparse.Namespace) -> RecordRequest | None:
    """The recording the command line asks for, if any."""
    if args.record is None:
        if args.record_dir is not None or args.baseline is not None:
            raise ValueError("--record-dir and --baseline need --record")
        return None
    directory = args.record_dir
    if directory is None:
        forces = outside_forces_request(args) or OutsideForces.of(scenarios_text(True))
        name = run_name(
            args.controller,
            args.stage,
            args.mode,
            args.dr,
            args.car,
            args.boost,
            forces,
            args.air,
        )
        directory = load_storage().recordings / name
    return RecordRequest(parse_choice(args.record), directory, args.baseline)


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Evaluate a controller on fixed seeds.")
    parser.add_argument("--controller", choices=["off", "pd", "ai", "hybrid"], required=True)
    parser.add_argument("--stage", choices=STAGE_NAMES, default="A")
    parser.add_argument("--mode", choices=["realistic", "arcade"], default="realistic")
    parser.add_argument("--episodes", type=positive_int, default=1000)
    parser.add_argument("--seed", type=int, default=0, help="first episode seed")
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH, help="for ai")
    parser.add_argument("--simulator", choices=SIMULATORS, default="rapier")
    parser.add_argument("--car", choices=tuple(CARS), default=DEFAULT_CAR, help="which car")
    parser.add_argument(
        "--air",
        choices=AIR_MODELS,
        default=DEFAULT_AIR,
        help="the air model; pressure is set up for --car reported",
    )
    parser.add_argument("--dr", action="store_true", help="domain randomization (SPEC §9.8)")
    parser.add_argument(
        "--keep-mode", action="store_true", help="with --dr, keep the mode's preset"
    )
    parser.add_argument(
        "--boost", action="store_true", help="with mujoco, hold Boost for every whole episode"
    )
    parser.add_argument(
        "--outside-forces",
        type=float,
        default=None,
        help="with mujoco, the strength of wind and shoves, 0 to 1 (default: scenarios.toml's)",
    )
    parser.add_argument("--no-wind", action="store_true", help="with --outside-forces, no wind")
    parser.add_argument("--no-shoves", action="store_true", help="with --outside-forces, no shoves")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="the folder to write the results in (default: results/, or results/mujoco/)",
    )
    parser.add_argument(
        "--record", help="with mujoco, write runs as MCAP: all, failed, changed or seeds"
    )
    parser.add_argument(
        "--record-dir",
        type=Path,
        default=None,
        help="an empty folder for --record (default: recordings/<run>, see run_storage.toml)",
    )
    parser.add_argument("--baseline", type=Path, help="the report --record changed compares with")
    args = parser.parse_args(argv)
    # MuJoCo's reports have the same names as Rapier's, so they never share a folder.
    default_out = RESULTS_DIR / "mujoco" if args.simulator == "mujoco" else RESULTS_DIR
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        report = evaluate(
            args.controller,
            args.stage,
            args.mode,
            args.episodes,
            args.seed,
            args.policy,
            args.dr,
            not args.keep_mode,
            simulator=args.simulator,
            record=record_request(args),
            car=args.car,
            boost=args.boost,
            outside_forces=outside_forces_request(args),
            air=args.air,
        )
    except ValueError as error:
        # Refused arguments and failed recordings (the C++ module's errors are ValueErrors).
        parser.error(str(error))
    # the result goes to stdout
    print(json.dumps(report["summary"], indent=2))
    log.info(f"wrote {write_report(report, args.out or default_out)}")


if __name__ == "__main__":
    main()

"""Fixed-seed evaluation of Off, PD or the trained AI (SPEC §10).

    python -m ninelives.eval --controller ai --stage A --mode realistic --episodes 1000 --seed 0
    ... --dr   # with domain randomization (SPEC §9.8); off by default
    ... --simulator mujoco --out results/mujoco   # on MuJoCo (ADR-004)
    ... --simulator mujoco --outside-forces 0.5   # wind and shoves (scenarios.toml)

With `--simulator mujoco --dr` the episodes draw the same cars and wind levels as Rapier's,
but the gusts come from the C++ generator.

`--stage G` flies the scenarios of configs/obstacles.toml, on MuJoCo only; without
`--seed` from the first validation seed, 20000000. A seed whose scenario is impossible
(the physical limit, docs/training-setup.md) is not flown, nor recorded, and no other seed
takes its place: the report lists it in `rejected_seeds`. `--save-scenarios <folder>` writes
each one as a file, and `--scenarios <file or folder>` flies saved files instead of
drawing from seeds; those files are named `..._scenarios.*`. A stage G report counts
successes by obstacle and variation and carries `obstacles_hash`, the fingerprint of the
obstacle settings the scenarios were drawn with (files drawn with different settings get
one hash of all of theirs).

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
`physics_fingerprint` (`ninelives.physics_fingerprint`), which sees the simulator's code,
`scenarios_hash`, the fingerprint of scenarios.toml as flown, and `randomize_mode` (false
with `--keep-mode`).
Its summary also counts the rare `situations` runs met, and `run_facts` says which each run
met, when it landed and how fast it hit (docs/run-analysis.md). It also has
`landing_scores`: landings and clean landings, each with a 95% interval
(`ninelives.clean_landing`).

On MuJoCo, `--record all|failed|changed|<seeds>` also writes each chosen run as an MCAP
file (docs/recording.md) in `--record-dir`; "changed" needs `--baseline <report.json>`.
"""

import argparse
import csv
import json
import logging
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from ninelives import fingerprint
from ninelives.clean_landing import count_landings, count_text, load_limits
from ninelives.env import performance_cores
from ninelives.mujoco_batch import mujoco_provenance, run_mujoco_eval
from ninelives.physics_fingerprint import cached_physics_fingerprint
from ninelives.provenance import provenance
from ninelives.recording import RecordRequest, RunRecording, parse_choice
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.run_storage import load_storage
from ninelives.saved_scenarios import (
    SavedScenario,
    flown_hash,
    obstacle_counts,
    read_scenarios,
)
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
from ninelives.train_config import ALL_STAGE_NAMES, SCENARIO_STAGE, VALIDATION_SEEDS
from ninelives_sim import run_eval, scenario_verdicts, text_hash

log = logging.getLogger(__name__)

RESULTS_DIR = REPO_ROOT / "results"
DEFAULT_EPISODES = 1000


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
    scenarios: Sequence[SavedScenario] | None = None,
    save_scenarios: Path | None = None,
) -> dict[str, Any]:
    """The eval report: settings, the SPEC §10 summary and every episode's row. `policy` is the
    exported policy file the AI and Hybrid controllers load; `randomize` gives every episode
    its own randomized car and world (SPEC §9.8); with `randomize_mode=False` the mode stays
    `mode`'s preset (a per-mode policy). `policy_json` (the exported text) replaces the
    file, e.g. for a checkpoint in training; `widened=False` runs the Stage A and F draws as
    they were before scenarios.toml's `[widening]`. Every row also has `preset`, `strength`
    and `spin_axis` (null where a stage has none). A `simulator="mujoco"` report also names
    it, MuJoCo's version, the car model, the physics fingerprint of this car, the hash of
    the scenarios text it flew and `randomize_mode`, and has `landing_scores`
    (`clean_landing.count_landings`); its randomized episodes' gusts differ from Rapier's.
    `record` (MuJoCo only) writes the runs it chooses; the report is the same. A
    `car` other than the default (`sim_config.CARS`) is named in the report; it flies on
    MuJoCo only. `inputs` (a training setup's car and texts) is flown instead of `car`'s
    files. `boost` (MuJoCo only) holds the Boost button on every car for its whole
    episode; the report names it. `outside_forces` (MuJoCo only) replaces the scenarios'
    setting; above strength 0 the report names it. `air` (`sim_config.AIR_MODELS`) other
    than the default is named in the report and changes its `physics_hash`. Stage G on
    MuJoCo also takes `scenarios`, saved files flown instead of `episodes` seeds from
    `first_seed`, and `save_scenarios`, the folder to write the flown scenarios to."""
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
    if (scenarios is not None or save_scenarios is not None) and (
        stage != SCENARIO_STAGE or simulator != "mujoco"
    ):
        raise ValueError(f'saved scenarios are of stage {SCENARIO_STAGE} on simulator "mujoco"')
    seeds: Sequence[int] = range(first_seed, first_seed + episodes)
    if scenarios is not None:
        if randomize:
            raise ValueError("a saved scenario holds its drawn car; randomize does not apply")
        seeds = [scenario.seed for scenario in scenarios]
        first_seed, episodes = min(seeds), len(seeds)
    inputs = inputs or SimInputs.read(car, air)
    if stage == SCENARIO_STAGE and not inputs.obstacles_toml:
        # Settings saved before stage G hold no catalogue: fly, and hash, the repo's.
        inputs = replace(inputs, obstacles_toml=SimInputs.read(car).obstacles_toml)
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
        **({} if scenarios is None else {"scenarios": True}),
        **_obstacles_header(stage, inputs, scenarios),
        **provenance(config, policy_json),
        **(_mujoco_header(config, inputs.urdf) if simulator == "mujoco" else {}),
    }
    args = (controller, config, episodes, first_seed, policy_json)
    if simulator == "mujoco":
        recording = None
        if record is not None:
            scenarios_toml = json.loads(config)["scenarios_toml"]
            if stage == SCENARIO_STAGE and scenarios is None:
                seeds = _recordable_seeds(config, seeds, record)
            recording = RunRecording(record, header, scenarios_toml, seeds, randomize_mode)
        threads = min(performance_cores(), episodes)
        text = run_mujoco_eval(
            *args,
            threads=threads,
            recording=recording,
            urdf=inputs.urdf,
            boost=boost,
            scenarios=scenarios,
            save_scenarios=save_scenarios,
        )
    else:
        text = run_eval(*args)
    report = json.loads(text)
    counts = {"obstacles": obstacle_counts(report["episodes"])} if stage == SCENARIO_STAGE else {}
    if simulator == "mujoco":
        counts["landing_scores"] = count_landings(report["episodes"], load_limits())
    # A MuJoCo report also has `run_facts`.
    return {**header, "summary": report.pop("summary"), **counts, **report}


def flyable_seeds(config_json: str, seeds: Sequence[int]) -> list[int]:
    """The stage G seeds among `seeds` whose scenarios are not impossible."""
    verdicts = scenario_verdicts(config_json, list(seeds))
    return [seed for seed, verdict in zip(seeds, verdicts, strict=True) if verdict != "impossible"]


def _recordable_seeds(config_json: str, seeds: Sequence[int], record: RecordRequest) -> list[int]:
    """The seeds that fly and so can be recorded. Refuses to record a rejected one."""
    flown = flyable_seeds(config_json, seeds)
    if not isinstance(record.choice, str):
        rejected = sorted(set(record.choice) & set(seeds) - set(flown))
        if rejected:
            raise ValueError(f"seeds {rejected} cannot be recorded: their scenarios are impossible")
    return flown


def _obstacles_header(
    stage: str, inputs: SimInputs, scenarios: Sequence[SavedScenario] | None
) -> dict[str, str]:
    """What a stage G report says about the obstacle settings as flown."""
    if stage != SCENARIO_STAGE:
        return {}
    if scenarios is not None:
        return {"obstacles_hash": flown_hash(scenarios)}
    return {"obstacles_hash": text_hash([inputs.obstacles_toml])}


def _mujoco_header(config_json: str, urdf: str) -> dict[str, Any]:
    """What a MuJoCo report says about its simulator and the draws it flew."""
    config = json.loads(config_json)
    return {
        **mujoco_provenance(urdf),
        "scenarios_hash": text_hash([config["scenarios_toml"]]),
        "randomize_mode": config["randomize_mode"],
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
    saved_scenarios: bool = False,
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
    if saved_scenarios:
        name += "_scenarios"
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
        report.get("scenarios", False),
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


def record_request(args: argparse.Namespace, saved_scenarios: bool = False) -> RecordRequest | None:
    """The recording the command line asks for, if any; `saved_scenarios` if the runs are
    flown from scenario files."""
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
            saved_scenarios,
        )
        directory = load_storage().recordings / name
    return RecordRequest(parse_choice(args.record), directory, args.baseline)


def resolve_run(args: argparse.Namespace) -> list[SavedScenario] | None:
    """Fills in the options that were left out, from `--scenarios`' files if given, and
    returns those files' scenarios. Refuses an option the files already decide."""
    if args.scenarios is None:
        args.stage = args.stage or "A"
        args.mode = args.mode or "realistic"
        args.car = args.car or DEFAULT_CAR
        args.episodes = args.episodes or DEFAULT_EPISODES
        if args.seed is None:
            args.seed = VALIDATION_SEEDS.start if args.stage == SCENARIO_STAGE else 0
        return None
    decided = {
        "--seed": args.seed is not None,
        "--episodes": args.episodes is not None,
        "--dr": args.dr,
        "--keep-mode": args.keep_mode,
        "--stage": args.stage not in (None, SCENARIO_STAGE),
    }
    refused = [option for option, given in decided.items() if given]
    if refused:
        raise ValueError(f"--scenarios already decides {', '.join(refused)}; leave it out")
    scenarios = read_scenarios(args.scenarios)
    for option in ("car", "mode"):
        saved, asked = getattr(scenarios[0], option), getattr(args, option)
        if asked not in (None, saved):
            raise ValueError(f"--{option} {asked}, but {args.scenarios} was saved for {saved!r}")
        setattr(args, option, saved)
    args.stage = SCENARIO_STAGE
    args.seed, args.episodes = min(s.seed for s in scenarios), len(scenarios)
    return scenarios


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Evaluate a controller on fixed seeds.")
    parser.add_argument("--controller", choices=["off", "pd", "ai", "hybrid"], required=True)
    parser.add_argument("--stage", choices=ALL_STAGE_NAMES, help="default: A")
    parser.add_argument("--mode", choices=["realistic", "arcade"], help="default: realistic")
    parser.add_argument("--episodes", type=positive_int, help=f"default: {DEFAULT_EPISODES}")
    parser.add_argument(
        "--seed", type=int, help="first episode seed (default: 0; stage G: 20000000)"
    )
    parser.add_argument(
        "--scenarios",
        type=Path,
        help="with mujoco, fly a saved scenario file, or every one in a folder (stage G)",
    )
    parser.add_argument(
        "--save-scenarios",
        type=Path,
        help="with mujoco and stage G, write each flown scenario to this folder",
    )
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH, help="for ai")
    parser.add_argument("--simulator", choices=SIMULATORS, default="rapier")
    parser.add_argument("--car", choices=tuple(CARS), help=f"which car (default: {DEFAULT_CAR})")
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
        scenarios = resolve_run(args)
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
            record=record_request(args, scenarios is not None),
            car=args.car,
            boost=args.boost,
            outside_forces=outside_forces_request(args),
            air=args.air,
            scenarios=scenarios,
            save_scenarios=args.save_scenarios,
        )
    except ValueError as error:
        # Refused arguments and failed recordings (the C++ module's errors are ValueErrors).
        parser.error(str(error))
    # the result goes to stdout
    counts = {"obstacles": report["obstacles"]} if "obstacles" in report else {}
    print(json.dumps({**report["summary"], **counts}, indent=2))
    if "landing_scores" in report:
        log.info(count_text(report["landing_scores"]))
    log.info(f"wrote {write_report(report, args.out or default_out)}")


if __name__ == "__main__":
    main()

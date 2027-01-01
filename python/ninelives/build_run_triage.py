"""Builds the data of the Runs page (web/runs.html) from MuJoCo evals and their recordings.

    python -m ninelives.build_run_triage --eval PD=pd --eval "Hybrid (PD + AI)=hybrid" \
        --out web/public/runs

Each `--eval` is `<label>=<controller>[:<policy file>]`; give two or more. Every eval flies
the same seeds, each on the same car: with `--dr` the randomized car its seed draws (with
`--keep-mode` in the mode's preset), with `--car` another car. The command then records,
for every eval, each seed whose `success` or `crash_cause` differs between any two of them,
plus the first `--shared-failures` seeds that failed in all of them, and writes the page's
files (docs/recording.md). The output folder is written whole or not at all, and an earlier
data set is replaced only with `--replace`.
"""

import argparse
import json
import logging
import re
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from ninelives.eval import evaluate, positive_int
from ninelives.mujoco_batch import car_urdf
from ninelives.recording import OUTCOME_FIELDS, RecordRequest
from ninelives.replay_recording import Run, read_run
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import CARS, DEFAULT_AIR, DEFAULT_CAR
from ninelives.train_config import STAGE_NAMES
from ninelives_sim import text_hash

log = logging.getLogger(__name__)

FORMAT = "ninelives.run_triage.v1"
INDEX_FILE = "index.json"
# The recording's `Shape` values, in order, as the page names them.
SHAPE_NAMES = ("plane", "box", "hull")
CONTROLLERS = ("off", "pd", "ai", "hybrid")
# Settings every report of one data set must share, or their seeds are not the same drops.
SHARED_SETTINGS = (
    "simulator",
    "stage",
    "mode",
    "widened",
    "randomized",
    "first_seed",
    "physics_hash",
    "car_model_hash",
    "mujoco_version",
)


@dataclass(frozen=True)
class Cars:
    """Which cars every eval of one data set flies."""

    randomize: bool = False
    randomize_mode: bool = True
    car: str = DEFAULT_CAR
    air: str = DEFAULT_AIR


DEFAULT_CARS = Cars()


@dataclass(frozen=True)
class EvalSpec:
    """One side of the comparison."""

    label: str
    controller: str
    policy: Path = DEFAULT_POLICY_PATH

    @property
    def id(self) -> str:
        """The label as a file and link name."""
        return re.sub(r"[^a-z0-9]+", "-", self.label.lower()).strip("-")


def parse_eval(text: str) -> EvalSpec:
    """`--eval`'s value, e.g. "PD=pd" or "New=hybrid:runs/new/policy.json"."""
    label, equals, rest = text.partition("=")
    controller, colon, policy = rest.partition(":")
    spec = EvalSpec(label.strip(), controller, Path(policy) if colon else DEFAULT_POLICY_PATH)
    if not equals or not spec.id or controller not in CONTROLLERS or (colon and not policy):
        raise argparse.ArgumentTypeError(
            f"{text!r} is not <label>=<controller>[:<policy file>] with a controller of "
            f"{', '.join(CONTROLLERS)}"
        )
    return spec


def require_comparable(reports: dict[str, dict[str, Any]]) -> None:
    """Refuses reports that did not fly the same drops of the same car."""
    (first_id, first), *others = reports.items()
    for other_id, other in others:
        differing = [key for key in SHARED_SETTINGS if first.get(key) != other.get(key)]
        if [row["seed"] for row in first["episodes"]] != [row["seed"] for row in other["episodes"]]:
            differing.append("seeds")
        if differing:
            raise ValueError(
                f"{first_id} and {other_id} cannot be compared: they differ in "
                f"{', '.join(differing)}"
            )


def choose_seeds(reports: Iterable[dict[str, Any]], shared_failures: int) -> list[int]:
    """The seeds worth recording: every one whose outcome differs, then the first
    `shared_failures` others that no eval succeeded on."""
    changed: list[int] = []
    failed: list[int] = []
    for rows in zip(*(report["episodes"] for report in reports), strict=True):
        if len({tuple(row[key] for key in OUTCOME_FIELDS) for row in rows}) > 1:
            changed.append(rows[0]["seed"])
        elif not any(row["success"] for row in rows):
            failed.append(rows[0]["seed"])
    return sorted(changed + failed[:shared_failures])


def single(value: float) -> float:
    """The shortest decimal that reads back as `value`'s 32-bit float."""
    return float(str(np.float32(value)))


def singles(values: Iterable[float]) -> list[float]:
    return [single(value) for value in values]


def xyz(vector: Any) -> list[float]:  # noqa: ANN401 - a protobuf message
    return singles((vector.x, vector.y, vector.z))


def xyzw(quaternion: Any) -> list[float]:  # noqa: ANN401 - a protobuf message
    return singles((quaternion.x, quaternion.y, quaternion.z, quaternion.w))


def pack_run(run: Run) -> dict[str, Any]:
    """A recorded run as the page reads it: one flat array per quantity, index i being
    step i + 1, the end of that step.

    The recording's pose, velocities, thrust, tank, wheel spin, steering and controller
    flag belong to that moment as they are. Its contacts, suspension, wheel contact and
    accelerometer describe the start of their step (docs/recording.md), so a step's values
    come from the next step's messages and the last step has none.
    """
    topics: dict[str, list[Any]] = {}
    events = []
    for message in run.messages:
        if message.topic == "/car/events":
            events.append({"step": message.step, "event": json.loads(message.decoded.json)})
        else:
            topics.setdefault(message.topic, []).append(message.decoded)
    poses = topics["/tf"]
    velocities = topics["/car/velocity"]
    wheels = topics["/car/wheels"]
    later_wheels = [step.wheels for step in wheels[1:]]
    return {
        "format": FORMAT,
        "seed": int(run.metadata["seed"]),
        "steps": len(poses),
        "position_m": [v for pose in poses for v in xyz(pose.translation)],
        "rotation_xyzw": [v for pose in poses for v in xyzw(pose.rotation)],
        "velocity_m_s": [v for step in velocities for v in xyz(step.linear_m_s)],
        "angular_velocity_rad_s": [v for step in velocities for v in xyz(step.angular_rad_s)],
        "thrust_n": [v for step in topics["/car/thrusters"] for v in singles(step.thrust_n)],
        "air_kg": singles(step.air_kg for step in topics["/car/tank"]),
        "spin_rad_s": [v for step in wheels for v in singles(w.spin_rad_s for w in step.wheels)],
        "steering_rad": singles(step.steering_angle_rad for step in wheels),
        "ai_in_control": [int(step.ai_in_control) for step in topics["/car/controller"]],
        "suspension_m": [v for step in later_wheels for v in singles(w.suspension_m for w in step)],
        "wheel_contact": [int(w.contact) for step in later_wheels for w in step],
        "accelerometer_m_s2": [
            v for step in topics["/car/sensors"][1:] for v in xyz(step.accelerometer_m_s2)
        ],
        # Per step, six values per contact: position, then the force on the car.
        "contacts": [
            [v for c in step.contacts for v in (*xyz(c.position_m), *xyz(c.force_n))]
            for step in topics["/car/contacts"][1:]
        ],
        "events": events,
        "obstacles": [pack_obstacle(o) for o in topics["/world/obstacles"][0].obstacles],
    }


def pack_obstacle(obstacle: Any) -> dict[str, Any]:  # noqa: ANN401 - a protobuf message
    """A fixed obstacle as the page reads it; only a hull has points."""
    packed = {
        "name": obstacle.name,
        "shape": SHAPE_NAMES[obstacle.shape],
        "position_m": xyz(obstacle.position_m),
        "orientation_xyzw": xyzw(obstacle.orientation),
        "half_size_m": xyz(obstacle.half_size_m),
    }
    if obstacle.points_m:
        packed["points_m"] = [v for point in obstacle.points_m for v in xyz(point)]
    return packed


def dump(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def fly(
    spec: EvalSpec,
    stage: str,
    mode: str,
    first_seed: int,
    episodes: int,
    cars: Cars,
    record: RecordRequest | None = None,
) -> dict[str, Any]:
    return evaluate(
        spec.controller,
        stage,
        mode,
        episodes,
        first_seed,
        spec.policy,
        randomize=cars.randomize,
        randomize_mode=cars.randomize_mode,
        simulator="mujoco",
        record=record,
        car=cars.car,
        air=cars.air,
    )


def record_runs(
    folder: Path,
    spec: EvalSpec,
    report: dict[str, Any],
    seeds: Sequence[int],
    stage: str,
    mode: str,
    first_seed: int,
    episodes: int,
    cars: Cars,
) -> None:
    """Flies `spec` again, recording `seeds`, and writes their packed runs into `folder`."""
    with tempfile.TemporaryDirectory() as recordings:
        recorded = Path(recordings) / spec.id
        request = RecordRequest(tuple(seeds), recorded)
        again = fly(spec, stage, mode, first_seed, episodes, cars, request)
        require_comparable({spec.id: report, f"the recording of {spec.id}": again})
        if again["episodes"] != report["episodes"]:
            raise ValueError(f"{spec.id} did not fly the same way twice")
        for seed in seeds:
            packed = pack_run(read_run(recorded / f"seed_{seed}.mcap"))
            (folder / f"seed_{seed}.json").write_text(dump(packed))


def write_data(
    folder: Path,
    specs: Sequence[EvalSpec],
    stage: str,
    mode: str,
    first_seed: int,
    episodes: int,
    shared_failures: int,
    cars: Cars,
) -> list[int]:
    """Writes the page's files into the empty `folder`; returns the recorded seeds."""
    reports = {spec.id: fly(spec, stage, mode, first_seed, episodes, cars) for spec in specs}
    require_comparable(reports)
    seeds = choose_seeds(reports.values(), shared_failures)
    urdf = car_urdf(cars.car)
    car_hash = text_hash([urdf])
    if any(report["car_model_hash"] != car_hash for report in reports.values()):
        raise ValueError("the car's URDF changed while the evals flew")
    car_file = f"car-{car_hash}.urdf"
    (folder / car_file).write_text(urdf, encoding="utf-8")
    (folder / "evals").mkdir()
    for spec in specs:
        (folder / "evals" / f"{spec.id}.json").write_text(dump(reports[spec.id]))
        runs = folder / "runs" / spec.id
        runs.mkdir(parents=True)
        if seeds:
            record_runs(
                runs, spec, reports[spec.id], seeds, stage, mode, first_seed, episodes, cars
            )
    first = next(iter(reports.values()))
    index = {
        "format": FORMAT,
        **{key: first[key] for key in SHARED_SETTINGS},
        "episodes": episodes,
        "randomize_mode": cars.randomize_mode,
        "car": car_file,
        "recorded_seeds": seeds,
        "evals": [
            {
                "id": spec.id,
                "label": spec.label,
                **{
                    key: reports[spec.id][key]
                    for key in ("controller", "policy_hash", "controller_config_hash", "git_sha")
                },
            }
            for spec in specs
        ],
    }
    (folder / INDEX_FILE).write_text(dump(index))
    return seeds


def require_replaceable(out: Path, replace: bool) -> None:
    """Refuses an output folder whose content this command would destroy unasked."""
    if not out.exists() or (out.is_dir() and not any(out.iterdir())):
        return
    if not (out / INDEX_FILE).is_file():
        raise ValueError(f"{out} is not empty and not a data set of this command")
    if not replace:
        raise ValueError(f"{out} already holds a data set; pass --replace to replace it")


def build(
    out: Path,
    specs: Sequence[EvalSpec],
    stage: str = "A",
    mode: str = "realistic",
    first_seed: int = 0,
    episodes: int = 1000,
    shared_failures: int = 10,
    replace: bool = False,
    cars: Cars = DEFAULT_CARS,
) -> list[int]:
    """Builds the data set in `out`; returns the recorded seeds. On any failure `out` is
    left as it was."""
    ids = [spec.id for spec in specs]
    if len(ids) < 2 or len(set(ids)) != len(ids):
        raise ValueError("give two or more --eval with different labels")
    require_replaceable(out, replace)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Beside `out`, so that moving the finished folder into place is a rename.
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=f".{out.name}-") as work:
        fresh = Path(work) / "new"
        fresh.mkdir()
        seeds = write_data(fresh, specs, stage, mode, first_seed, episodes, shared_failures, cars)
        previous = Path(work) / "previous"
        if out.exists():
            out.rename(previous)
        try:
            fresh.rename(out)
        except OSError:
            if previous.exists():
                previous.rename(out)
            raise
    return seeds


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Build the data of the Runs page.")
    parser.add_argument(
        "--eval",
        dest="evals",
        type=parse_eval,
        action="append",
        required=True,
        help="<label>=<controller>[:<policy file>]; give two or more",
    )
    parser.add_argument("--stage", choices=STAGE_NAMES, default="A")
    parser.add_argument("--mode", choices=["realistic", "arcade"], default="realistic")
    parser.add_argument("--dr", action="store_true", help="domain randomization (SPEC §9.8)")
    parser.add_argument(
        "--keep-mode", action="store_true", help="with --dr, keep the mode's preset"
    )
    parser.add_argument("--car", choices=tuple(CARS), default=DEFAULT_CAR, help="which car")
    parser.add_argument("--seed", type=int, default=0, help="first episode seed")
    parser.add_argument("--episodes", type=positive_int, default=1000)
    parser.add_argument(
        "--shared-failures",
        type=int,
        default=10,
        help="how many seeds that failed in every eval to record as well",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--replace", action="store_true", help="replace the data set in --out")
    args = parser.parse_args(argv)
    if args.shared_failures < 0:
        parser.error("--shared-failures must not be negative")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        seeds = build(
            args.out,
            args.evals,
            args.stage,
            args.mode,
            args.seed,
            args.episodes,
            args.shared_failures,
            args.replace,
            Cars(args.dr, not args.keep_mode, args.car),
        )
    except (OSError, ValueError, ImportError) as error:
        parser.error(str(error))
    size = sum(path.stat().st_size for path in args.out.rglob("*") if path.is_file())
    log.info(f"wrote {args.out}: {len(seeds)} recorded seeds, {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()

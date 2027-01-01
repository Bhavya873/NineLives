"""Which runs of a MuJoCo eval are recorded, and what each file says about its run
(docs/recording.md). The C++ recorder writes the files; this only chooses and describes them.

`ninelives.eval --simulator mujoco --record all|failed|changed|<seeds>` builds a
`RecordRequest`; `run_mujoco_eval` turns it into a `RunRecording` for the flight.
"""

import json
import logging
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ninelives import fingerprint
from ninelives.sim_config import DEFAULT_AIR, DEFAULT_CAR, OutsideForces
from ninelives_sim import text_hash

log = logging.getLogger(__name__)

SCHEMA_VERSION = "ninelives.recording.v1"
# The choices that name runs by how they ended; anything else is a list of seeds.
OUTCOME_CHOICES = ("all", "failed", "changed")
# What a changed run differs from the baseline's in.
OUTCOME_FIELDS = ("success", "crash_cause")
# What a file written before these were recorded means by leaving them out.
EARLIER_DEFAULTS = {
    "randomized": "false",
    "randomize_mode": "true",
    "car": DEFAULT_CAR,
    "air": DEFAULT_AIR,
    "boost": "false",
    "outside_forces": json.dumps(asdict(OutsideForces())),
    fingerprint.KEY: fingerprint.NO_FINGERPRINT,
}


@dataclass
class RecordRequest:
    """What to record: `choice` is one of `OUTCOME_CHOICES` or the seeds themselves;
    `baseline` is the eval report that "changed" compares with."""

    choice: str | tuple[int, ...]
    directory: Path
    baseline: Path | None = None
    # Filled when the recording finishes: how often the simulator waited for the writer.
    waits: int = 0


def parse_choice(text: str) -> str | tuple[int, ...]:
    """`--record`'s value: "all", "failed", "changed" or seeds such as "3,17,40"."""
    if text in OUTCOME_CHOICES:
        return text
    try:
        seeds = tuple(int(part) for part in text.split(","))
    except ValueError:
        raise ValueError(
            f"record must be one of {', '.join(OUTCOME_CHOICES)} or seeds like 3,17, not {text!r}"
        ) from None
    if len(set(seeds)) != len(seeds):
        raise ValueError(f"record names a seed twice: {text}")
    return seeds


def seed_span(seeds: Sequence[int]) -> str:
    """An eval's seeds as its errors name them."""
    return f"{min(seeds)} to {max(seeds)}"


def read_baseline(
    path: Path, header: dict[str, Any], seeds: Sequence[int]
) -> dict[int, dict[str, Any]]:
    """The rows of the baseline report by seed, refusing one that did not fly these runs."""
    try:
        report = json.loads(path.read_text())
        rows = {
            row["seed"]: {key: row[key] for key in OUTCOME_FIELDS} for row in report["episodes"]
        }
        # A report that names no simulator is a Rapier one, and one that names no car or
        # air flew the default.
        unnamed = {"simulator": "rapier", "car": DEFAULT_CAR, "air": DEFAULT_AIR, "boost": False}
        differing = [
            key
            for key in (
                "simulator",
                "controller",
                "stage",
                "mode",
                "widened",
                "randomized",
                "car",
                "air",
                "boost",
                "outside_forces",
                "obstacles_hash",
            )
            if report.get(key, unnamed.get(key)) != header.get(key, unnamed.get(key))
        ]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"cannot read the baseline report {path}: {error!r}") from error
    if differing:
        raise ValueError(f"the baseline {path} has another {', '.join(differing)}")
    if set(rows) != set(seeds):
        raise ValueError(f"the baseline {path} does not hold exactly the seeds {seed_span(seeds)}")
    return rows


def fingerprint_text(report: dict[str, Any]) -> str:
    """A report's fingerprint as a recording keeps it."""
    stored = report.get(fingerprint.KEY)
    return fingerprint.NO_FINGERPRINT if stored is None else json.dumps(stored, sort_keys=True)


class RunRecording:
    """One eval's recording: checked before anything flies, finished once it has."""

    def __init__(
        self,
        request: RecordRequest,
        header: dict[str, Any],
        scenarios_toml: str,
        seeds: Sequence[int],
        randomize_mode: bool,
    ) -> None:
        """`header` is the eval report's settings; `seeds` are the runs it flies;
        `randomize_mode` is whether randomized runs draw the mode too."""
        if (request.choice == "changed") != (request.baseline is not None):
            raise ValueError('a baseline report goes with record "changed", and only with it')
        chosen = () if isinstance(request.choice, str) else request.choice
        outside = [seed for seed in chosen if seed not in seeds]
        if outside:
            raise ValueError(f"seeds {outside} are not in this eval ({seed_span(seeds)})")
        self.request = request
        self.header = header
        self.outside_forces = OutsideForces.of(scenarios_toml)
        self.scenarios_hash = text_hash([scenarios_toml])
        self.seeds = seeds
        self.randomize_mode = randomize_mode
        # What each randomized run drew, by seed, as JSON.
        self.drawn: dict[int, str] = {}
        # Each stage G run's scenario as its saved file, by seed.
        self.scenarios: dict[int, str] = {}
        self.baseline = (
            None if request.baseline is None else read_baseline(request.baseline, header, seeds)
        )
        self.recorder: Any = None

    def open(self, module: Any, batch: Any, flights: Any) -> Any:  # noqa: ANN401
        """The C++ recorder for `batch`, whose cars fly `flights` (a `MujocoEval`) and are
        placed. Every run that might be kept is recorded."""
        chosen = self.seeds if isinstance(self.request.choice, str) else self.request.choice
        courses = flights.course_jsons()
        cars = {seed: car for car, seed in enumerate(self.seeds)}
        runs = [(cars[seed], seed, courses[cars[seed]]) for seed in chosen]
        texts = zip(self.seeds, flights.scenario_jsons(), strict=True)
        self.scenarios = {seed: text for seed, text in texts if text}
        if self.header["randomized"]:
            self.drawn = dict(zip(self.seeds, flights.drawn_values_jsons(), strict=True))
        self.recorder = module.Recorder(batch, self.request.directory, runs)
        return self.recorder

    def kept_seeds(self, rows: Sequence[dict[str, Any]]) -> list[int]:
        """The seeds whose files stay, given how each run ended."""
        choice = self.request.choice
        if not isinstance(choice, str):
            return list(choice)
        if choice == "all":
            return [row["seed"] for row in rows]
        if choice == "failed":
            return [row["seed"] for row in rows if not row["success"]]
        assert self.baseline is not None
        return [
            row["seed"]
            for row in rows
            if any(row[key] != self.baseline[row["seed"]][key] for key in OUTCOME_FIELDS)
        ]

    def metadata(self, row: dict[str, Any]) -> dict[str, str]:
        """A run's file metadata: all that is needed to fly it again, and how it ended.
        Nothing that changes from one identical run to the next, such as the time."""
        header = self.header
        drawn = {"drawn": self.drawn[row["seed"]]} if header["randomized"] else {}
        scenario = {}
        if row["seed"] in self.scenarios:
            text = self.scenarios[row["seed"]]
            scenario = {"scenario": text, "obstacles_hash": json.loads(text)["settings_hash"]}
        return {
            **drawn,
            **scenario,
            "randomized": json.dumps(header["randomized"]),
            "randomize_mode": json.dumps(self.randomize_mode),
            "car": header.get("car", DEFAULT_CAR),
            "air": header.get("air", DEFAULT_AIR),
            "boost": json.dumps(header.get("boost", False)),
            "outside_forces": json.dumps(asdict(self.outside_forces)),
            "schema_version": SCHEMA_VERSION,
            "seed": str(row["seed"]),
            "result": json.dumps(row, sort_keys=True),
            "controller": header["controller"],
            "stage": header["stage"],
            "mode": header["mode"],
            "widened": json.dumps(header["widened"]),
            "policy_hash": header["policy_hash"] or "none",
            "controller_config_hash": header["controller_config_hash"],
            "generator_config_hash": self.scenarios_hash,
            "physics_hash": header["physics_hash"],
            "car_model_hash": header["car_model_hash"],
            "mujoco_version": header["mujoco_version"],
            "git_sha": header["git_sha"],
            fingerprint.KEY: fingerprint_text(header),
        }

    def finish(self, rows: Sequence[dict[str, Any]]) -> None:
        """Completes the chosen files and deletes the others."""
        by_seed = {row["seed"]: row for row in rows}
        keep = {seed: self.metadata(by_seed[seed]) for seed in self.kept_seeds(rows)}
        self.recorder.finish(keep)
        self.request.waits = self.recorder.waits
        log.info(
            f"recorded {len(keep)} runs in {self.request.directory} "
            f"(the simulator waited for the writer {self.request.waits} times)"
        )

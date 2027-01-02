"""Flies a recorded run again and compares it, message by message (docs/recording.md).

    python -m ninelives.replay_recording <root>/recordings/pd_A_realistic/seed_3.mcap
    ... --policy <file>   # the policy an ai or hybrid run was flown with

Exits 0 when every message of every step is the same, and non-zero on the first difference
or when the run cannot be flown as it was: a config, the car, the policy or MuJoCo changed.
A different git commit alone is reported and the run is compared anyway. For a randomized
run, each drawn value that differs from the file's is named, in a refusal too. A stage G
run is flown from the scenario its file holds, so it does not need the generator.
"""

import argparse
import json
import logging
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path

from mcap.exceptions import McapError
from mcap.reader import make_reader
from mcap_protobuf.decoder import DecoderFactory

from ninelives.eval import evaluate
from ninelives.recording import EARLIER_DEFAULTS, SCHEMA_VERSION, RecordRequest
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.saved_scenarios import SavedScenario
from ninelives.sim_config import OutsideForces

log = logging.getLogger(__name__)

# Metadata that must match for the flight to be the same one.
MUST_MATCH = (
    "schema_version",
    "policy_hash",
    "controller_config_hash",
    "generator_config_hash",
    "physics_hash",
    "car_model_hash",
    "mujoco_version",
)
# Everything a replay reads from a file's metadata.
NEEDED = (*MUST_MATCH, "seed", "controller", "stage", "mode", "widened", "git_sha", "result")
# A file written before drawn cars were recorded has no message on this topic.
COURSE_TOPIC = "/world/course"
# Result row fields newer than the first recordings.
NEWER_RESULT_FIELDS = ("body_touched", "settle_after_landing_s")


@dataclass(frozen=True)
class Message:
    topic: str
    step: int
    data: bytes
    decoded: object


@dataclass(frozen=True)
class Run:
    metadata: dict[str, str]
    messages: list[Message]


def read_run(path: Path) -> Run:
    """A recorded run, its messages in the order they were written."""
    try:
        with path.open("rb") as file:
            reader = make_reader(file, decoder_factories=[DecoderFactory()])
            metadata = {r.name: r.metadata for r in reader.iter_metadata()}["run"]
            messages = [
                Message(channel.topic, message.sequence, message.data, decoded)
                for _, channel, message, decoded in reader.iter_decoded_messages(
                    log_time_order=False
                )
            ]
    # struct.error: the reader's own for a file cut off within its first bytes.
    except (McapError, KeyError, struct.error) as error:
        raise ValueError(f"{path} is not a complete recording: {error!r}") from error
    needed = (*NEEDED, "drawn") if metadata.get("randomized") == "true" else NEEDED
    missing = [key for key in needed if key not in metadata]
    if missing:
        raise ValueError(
            f"{path} is not a complete recording: its metadata lacks {', '.join(missing)}"
        )
    return Run(metadata, messages)


def first_difference(recorded: list[Message], flown: list[Message]) -> str | None:
    """Where the two runs first differ, or None if they are the same."""
    for old, new in zip(recorded, flown, strict=False):
        if (old.step, old.topic) != (new.step, new.topic):
            return (
                f"step {old.step}: the recording has {old.topic} where the new flight has "
                f"{new.topic} at step {new.step}"
            )
        if old.data != new.data:
            return (
                f"step {old.step}, {old.topic} differs.\nrecorded:\n{old.decoded}\n"
                f"flown again:\n{new.decoded}"
            )
    if len(recorded) != len(flown):
        return f"the recording has {len(recorded)} messages, the new flight {len(flown)}"
    return None


def same_result(recorded: str, flown: str) -> bool:
    """Whether two result rows agree. A file from before rows had one of
    `NEWER_RESULT_FIELDS` is not asked for it."""
    old, new = json.loads(recorded), json.loads(flown)
    if isinstance(old, dict):
        for name in NEWER_RESULT_FIELDS:
            if name not in old:
                new.pop(name)
    return old == new


def named_values(drawn: str) -> dict[str, object]:
    """A file's drawn values by name; one of a group is named `<group>.<name>`."""
    values = json.loads(drawn)
    if not isinstance(values, dict):
        raise ValueError(f"the drawn values are not a JSON object: {drawn}")
    named: dict[str, object] = {}
    for name, value in values.items():
        if isinstance(value, dict):
            named.update({f"{name}.{part}": inner for part, inner in value.items()})
        else:
            named[name] = value
    return named


def drawn_difference(recorded: str, again: str) -> str | None:
    """Every drawn value that the file and the new draw disagree on, or None."""
    old, new = named_values(recorded), named_values(again)
    differing = [
        f"{name}: the file has {old.get(name, 'no value')}, drawn again {new.get(name, 'no value')}"
        for name in sorted(old.keys() | new.keys())
        if name not in old or name not in new or old[name] != new[name]
    ]
    if not differing:
        return None
    return "drawn values differ.\n" + "\n".join(differing)


def fly_again(metadata: dict[str, str], policy: Path) -> Run:
    """The recorded seed flown and recorded with today's code and configs."""
    seed = int(metadata["seed"])
    scenarios = None
    if "scenario" in metadata:
        scenarios = [SavedScenario.of("the recording's scenario", metadata["scenario"])]
    with tempfile.TemporaryDirectory() as folder:
        evaluate(
            metadata["controller"],
            metadata["stage"],
            metadata["mode"],
            episodes=1,
            first_seed=seed,
            policy=policy,
            # The scenario holds what a randomized run drew.
            randomize=scenarios is None and metadata["randomized"] == "true",
            randomize_mode=metadata["randomize_mode"] == "true",
            car=metadata["car"],
            air=metadata["air"],
            boost=metadata["boost"] == "true",
            outside_forces=OutsideForces(**json.loads(metadata["outside_forces"])),
            widened=metadata["widened"] == "true",
            simulator="mujoco",
            record=RecordRequest((seed,), Path(folder)),
            scenarios=scenarios,
        )
        return read_run(Path(folder) / f"seed_{seed}.mcap")


def replay(path: Path, policy: Path = DEFAULT_POLICY_PATH) -> str | None:
    """Flies the run in `path` again; the first difference, or None. Raises ValueError if
    it cannot be flown as it was."""
    recorded = read_run(path)
    version = recorded.metadata["schema_version"]
    if version != SCHEMA_VERSION:
        raise ValueError(f"{path} has schema {version}; this reads {SCHEMA_VERSION}")
    settings = {**EARLIER_DEFAULTS, **recorded.metadata}
    flown = fly_again(settings, policy)
    drawn = None
    if settings["randomized"] == "true" and "scenario" not in settings:
        drawn = drawn_difference(recorded.metadata["drawn"], flown.metadata["drawn"])
    changed = [key for key in MUST_MATCH if recorded.metadata[key] != flown.metadata[key]]
    if changed:
        refusal = f"cannot fly this run as it was: {', '.join(changed)} changed"
        raise ValueError(refusal if drawn is None else f"{refusal}\n{drawn}")
    if recorded.metadata["git_sha"] != flown.metadata["git_sha"]:
        log.info(
            f"recorded at commit {recorded.metadata['git_sha']}, "
            f"flying at {flown.metadata['git_sha']}"
        )
    if drawn is not None:
        return drawn
    messages = flown.messages
    if "randomized" not in recorded.metadata:
        messages = [message for message in messages if message.topic != COURSE_TOPIC]
    difference = first_difference(recorded.messages, messages)
    if difference is None and not same_result(
        recorded.metadata["result"], flown.metadata["result"]
    ):
        return "every message is the same, but the result in the metadata differs"
    return difference


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Fly a recorded run again and compare.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        difference = replay(args.file, args.policy)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if difference is not None:
        raise SystemExit(difference)
    log.info(f"{args.file}: every step is the same")


if __name__ == "__main__":
    main()

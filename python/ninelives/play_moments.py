"""Shared play moments on the owner's machine (docs/contracts/play-moments.md): reads a
JSON Lines file of them and splits it, by id, into the moments training starts from and the
ones only the `play` eval cell flies. Rust checks every line and gives the ids.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from ninelives.sim_config import REPO_ROOT
from ninelives_sim import read_play_moments, text_hash

# Where `ninelives.pull_moments` puts the download; ignored by git.
DEFAULT_MOMENTS_PATH = REPO_ROOT / "data" / "play_moments.jsonl"
# One moment in this many is held out, picked by its id alone: a moment stays on its side
# however many others the file gains or loses. Changing this moves moments that training
# has already seen into the held-out set.
HELD_OUT_EVERY = 5
# The file in a run folder that says its policy has trained on moments, or may have. A run
# that never did has no such file.
RECORD_FILE = "play_moments.jsonl"
# `train` copies its config into every run folder, so a folder without it is not one.
RUN_CONFIG_FILE = "config.yaml"
# The record entry of a warm start from a checkpoint whose history cannot be told.
UNKNOWN_KEY = "unknown_history_from"


@dataclass(frozen=True)
class Moment:
    """One checked moment: its id and its canonical JSON line."""

    moment_id: str
    json_line: str


@dataclass(frozen=True)
class MomentFile:
    """A read moments file: the fingerprint of its text and its distinct moments."""

    path: Path
    file_hash: str
    moments: tuple[Moment, ...]

    def training(self) -> list[Moment]:
        """The moments training may start from."""
        return [moment for moment in self.moments if not is_held_out(moment.moment_id)]

    def held_out(self) -> list[Moment]:
        """The moments only the `play` eval cell flies."""
        return [moment for moment in self.moments if is_held_out(moment.moment_id)]

    def record(self) -> dict[str, str | int]:
        """What a run's provenance keeps about the file: its hash and count, never the
        moments themselves."""
        return {"play_moments_hash": self.file_hash, "play_moments_count": len(self.moments)}


def is_held_out(moment_id: str) -> bool:
    """True if the moment with this id is never trained on."""
    return int(moment_id, 16) % HELD_OUT_EVERY == 0


def parse_moments(text: str) -> tuple[Moment, ...]:
    """The distinct moments of a JSON Lines text, in order of first appearance. Raises
    ValueError naming the first bad line."""
    try:
        read = read_play_moments(text)
    except ValueError as error:
        # The message quotes the text, which came from a server and from strangers.
        raise ValueError(printable(str(error))) from None
    moments = {moment_id: Moment(moment_id, line) for moment_id, line in read}
    return tuple(moments.values())


def printable(text: str) -> str:
    """`text` with "?" for every character that is not printable, such as a terminal
    escape code."""
    return "".join(character if character.isprintable() else "?" for character in text)


def read_moments(path: Path) -> MomentFile:
    """Reads and checks a moments file; the error names the file and the line."""
    if not path.is_file():
        raise FileNotFoundError(
            f"no moments file at {path}; download it with python -m ninelives.pull_moments"
        )
    try:
        text = path.read_text(encoding="utf-8")
        moments = parse_moments(text)
    except ValueError as error:
        raise ValueError(f"{path}: {error}") from error
    return MomentFile(path, text_hash([text]), moments)


def as_jsonl(moments: list[Moment]) -> str:
    """Moments as the JSON Lines text Rust takes."""
    return "".join(f"{moment.json_line}\n" for moment in moments)


def trained_on_moments(run_dir: Path) -> bool | None:
    """Whether the run in `run_dir` trained on moments, itself or through its warm starts.
    None if that cannot be told: `run_dir` is not a run folder, or one of its warm starts
    came from a checkpoint outside a run folder."""
    record = run_dir / RECORD_FILE
    if not record.is_file():
        return False if (run_dir / RUN_CONFIG_FILE).is_file() else None
    entries = [json.loads(line) for line in record.read_text().splitlines()]
    if any(UNKNOWN_KEY not in entry for entry in entries):
        return True
    return None


def run_folder_of(checkpoint: Path) -> Path:
    """The run folder a checkpoint belongs in: runs/<id> for runs/<id>/<name> and for
    runs/<id>/checkpoints/<steps>."""
    folder = checkpoint.resolve().parent
    return folder.parent if folder.name == "checkpoints" else folder


def record_training_start(
    run_dir: Path,
    steps: int,
    moments_record: dict[str, str | int] | None,
    init_from: Path | None,
) -> None:
    """Adds one start of a run to its record: the moments file it trains on (hash and count
    only), and what is known of the checkpoint it warm-starts from, if that trained on
    moments or cannot be told. A start with neither writes nothing."""
    entries: list[dict[str, str | int]] = []
    if init_from is not None:
        inherited = trained_on_moments(run_folder_of(init_from))
        if inherited is not False:
            key = "inherited_from" if inherited else UNKNOWN_KEY
            entries.append({"steps": steps, key: str(init_from)})
    if moments_record is not None:
        entries.append({"steps": steps, **moments_record})
    if not entries:
        return
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / RECORD_FILE).open("a") as file:
        file.writelines(f"{json.dumps(entry)}\n" for entry in entries)

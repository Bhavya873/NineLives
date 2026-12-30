"""Shared play moments on the owner's machine (docs/contracts/play-moments.md): reads a
JSON Lines file of them and splits it, by id, into the moments training starts from and the
ones only the `play` eval cell flies. Rust checks every line and gives the ids.
"""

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
    moments = {moment_id: Moment(moment_id, line) for moment_id, line in read_play_moments(text)}
    return tuple(moments.values())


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

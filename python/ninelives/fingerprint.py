"""What a physics fingerprint holds and how two of them compare. No simulator imports, so
whatever only reads results can use it (`ninelives.physics_fingerprint` flies them).
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# The key reports and saved fingerprint files keep it under.
KEY = "physics_fingerprint"
# What a recording or a table says of a result made without one.
NO_FINGERPRINT = "no fingerprint"


@dataclass(frozen=True)
class PhysicsFingerprint:
    """The hashes of the fixed flights, and what flew them. Results can differ between
    platforms and MuJoCo versions, so only fingerprints that share both can be compared."""

    platform: str
    mujoco_version: str
    # (flight, hash) and (part left out, why), each sorted by name.
    flights: tuple[tuple[str, str], ...]
    skipped: tuple[tuple[str, str], ...] = ()

    @property
    def hash(self) -> str:
        """One hash over every flight's."""
        return hashlib.sha256(json.dumps(self.flights).encode()).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        """As reports keep it; a fresh copy on every call."""
        return {
            "hash": self.hash,
            "platform": self.platform,
            "mujoco_version": self.mujoco_version,
            "flights": dict(self.flights),
            "skipped": dict(self.skipped),
        }


def from_report(report: Mapping[str, Any]) -> PhysicsFingerprint | None:
    """The fingerprint a report or saved file holds, or None for one made without.
    ValueError if it holds something else."""
    stored = report.get(KEY)
    if stored is None:
        return None
    try:
        texts = [stored["platform"], stored["mujoco_version"]]
        flights = tuple(sorted(stored["flights"].items()))
        skipped = tuple(sorted(stored["skipped"].items()))
        texts += [text for pair in (*flights, *skipped) for text in pair]
        stored_hash = stored["hash"]
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{KEY} is incomplete or not an object: {error!r}") from error
    if not flights or not all(isinstance(text, str) for text in texts):
        raise ValueError(f"{KEY} must name its platform, MuJoCo version and flights as text")
    fingerprint = PhysicsFingerprint(texts[0], texts[1], flights, skipped)
    if stored_hash != fingerprint.hash:
        raise ValueError(f"{KEY}: the hash does not match the flights")
    return fingerprint


def incomparable(before: PhysicsFingerprint, after: PhysicsFingerprint) -> str | None:
    """Why the two cannot be compared, or None if they can."""
    if before.platform != after.platform:
        return (
            f"they are from different platforms ({before.platform} and {after.platform}), and "
            "fingerprints are never compared across platforms"
        )
    if before.mujoco_version != after.mujoco_version:
        return (
            f"they are from different MuJoCo versions ({before.mujoco_version} and "
            f"{after.mujoco_version})"
        )
    return None


def changed_flights(before: PhysicsFingerprint, after: PhysicsFingerprint) -> list[str]:
    """The flights that differ, or that only one of the two flew."""
    old, new = dict(before.flights), dict(after.flights)
    return sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))

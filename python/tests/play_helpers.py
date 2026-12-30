"""Made-up play moments for tests. No player made them, so nothing measured on them is a
training result."""

import json
from pathlib import Path

from ninelives.provenance import provenance
from ninelives.sim_config import load_sim_config


def made_up_line(number: int) -> str:
    """Made-up moment `number`: a car upside down low above flat ground, rolling."""
    return json.dumps(
        {
            "v": 1,
            "physics_hash": provenance(load_sim_config(), None)["physics_hash"],
            "course": "flat",
            "mode": "realistic" if number % 2 else "arcade",
            "wind": {"level": "off", "yaw_rad": 0.0},
            "position_m": [0.0, 3.0 + 0.1 * number, 0.0],
            "rotation_xyzw": [1.0, 0.0, 0.0, 0.0],
            "velocity_m_s": [0.0, 0.0, 0.0],
            "spin_rad_s": [3.0, 0.0, 0.0],
            "air_kg": 200.0,
        }
    )


def made_up_jsonl(count: int = 30) -> str:
    """`count` different made-up moments, one per line: enough for both sides of the split."""
    return "".join(f"{made_up_line(number)}\n" for number in range(count))


def made_up_file(folder: Path, count: int = 150) -> Path:
    """A moments file of made-up moments in `folder`: by default enough held-out ones for
    the `play` cell."""
    path = folder / "made_up_moments.jsonl"
    path.write_text(made_up_jsonl(count))
    return path

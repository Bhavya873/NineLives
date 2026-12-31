"""Where recorded runs and their tables are kept (configs/run_storage.toml,
docs/run-analysis.md). Training checkpoints share the root folder but not the two folders
named here.
"""

import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT

SETTINGS_PATH = CONFIGS_DIR / "run_storage.toml"


@dataclass(frozen=True)
class RunStorage:
    root: Path
    limit_bytes: int

    @property
    def recordings(self) -> Path:
        return self.root / "recordings"

    @property
    def tables(self) -> Path:
        return self.root / "tables"


def shared_runs_folder(repo: Path = REPO_ROOT) -> Path:
    """`runs/` beside the git directory that all worktrees of `repo` share; `repo/runs`
    outside a checkout."""
    try:
        found = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"], cwd=repo, capture_output=True, text=True
        )
    except FileNotFoundError:  # no git on this machine
        return repo / "runs"
    if found.returncode != 0:
        return repo / "runs"
    return (repo / found.stdout.strip()).resolve().parent / "runs"


def load_storage(settings: Path = SETTINGS_PATH, root: Path | None = None) -> RunStorage:
    """The settings in `settings`; `root` overrides the folder it names."""
    try:
        values = tomllib.loads(settings.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{settings} is not TOML: {error}") from error
    unknown = sorted(set(values) - {"root", "limit_gb"})
    if unknown:
        raise ValueError(f"{settings} has unknown settings: {', '.join(unknown)}")
    limit_gb = values.get("limit_gb")
    if type(limit_gb) not in (int, float) or not limit_gb > 0:
        raise ValueError(f"{settings} needs limit_gb, a number above 0, not {limit_gb!r}")
    if root is None and "root" in values:
        if not isinstance(values["root"], str) or not values["root"]:
            raise ValueError(f"{settings}: root must be a folder path, not {values['root']!r}")
        root = REPO_ROOT / Path(values["root"]).expanduser()
    return RunStorage((root or shared_runs_folder()).resolve(), round(limit_gb * 1e9))

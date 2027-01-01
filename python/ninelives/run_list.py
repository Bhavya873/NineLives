"""Trains the runs of a list one after another, and carries on where it stopped.

    python -m ninelives.run_list --list configs/night.yaml --max-minutes 480

The list is a YAML file of `runs`, each with an `id`, a `config` (a training YAML, from the
repo root) and optionally `set` (`name=value` changes, as train's `--set`).

Before anything trains, `runs/lists/<list file name>/manifest.json` records each run's id
and the hash of its final settings, which are saved beside it; the runs train from those
files. Everything is in the main checkout's `runs/` and `mlruns/`, whichever worktree the
command runs from. Run it again to go on: finished runs are skipped, a partial or failed one
resumes from its `latest/`, and a changed list or setting is refused by name.
"""

import argparse
import contextlib
import fcntl
import json
import logging
import re
import sys
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml

from ninelives.compare_cars import positive_number
from ninelives.mlflow_store import load_mlflow_module
from ninelives.provenance import git_sha
from ninelives.run_files import STATE_FILE, recover_checkpoint
from ninelives.run_storage import shared_runs_folder
from ninelives.safe_files import write_atomically
from ninelives.saved_settings import (
    differing_settings,
    read_saved,
    saved_text,
    settings_hash,
    start_record,
)
from ninelives.setup_loader import Setup, load_setup
from ninelives.sim_config import REPO_ROOT
from ninelives.train import train
from ninelives.training_setup import diff_lines

log = logging.getLogger(__name__)

# A run id or list name: one plain folder name.
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+)*")
# Folders of runs/ that are not runs, and the endings a checkpoint save uses.
RESERVED_IDS = ("lists", "recordings", "tables")
RESERVED_ENDINGS = (".partial", ".old")
LISTS_DIR = "lists"
MANIFEST_FILE = "manifest.json"
MANIFEST_FORMAT = 1
# The simulator's texts that a settings comparison does not show value by value.
WHOLE_TEXTS = ("urdf", "pieces_json")


@dataclass(frozen=True)
class Entry:
    """One run as the list file asks for it."""

    id: str
    config: str
    assignments: list[str]


@dataclass
class ListedRun:
    """One run in the manifest."""

    id: str
    config: str
    assignments: list[str]
    settings_hash: str
    # Which preset or flag gave each changed setting.
    sources: dict[str, str]
    # "pending", "running", "stopped" (time limit or Ctrl-C), "failed" or "finished".
    state: str = "pending"
    # When each training chunk began, and on which commit.
    starts: list[dict[str, str]] = field(default_factory=list)
    finished_utc: str | None = None
    steps: int = 0
    error: str | None = None


@dataclass
class Manifest:
    list_file: str
    created_utc: str
    commit: str
    runs: list[ListedRun]
    format: int = MANIFEST_FORMAT


def now_utc() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def read_list(path: Path) -> list[Entry]:
    """The runs of the list file; raises ValueError saying what is wrong with it."""
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict) or set(raw) != {"runs"} or not isinstance(raw["runs"], list):
        raise ValueError(f"{path} must hold one key, `runs`, with a list of runs")
    if not raw["runs"]:
        raise ValueError(f"{path} lists no runs")
    entries = [read_entry(path, item) for item in raw["runs"]]
    # Folder names that differ only in case are one folder on macOS.
    ids = [entry.id.lower() for entry in entries]
    repeated = sorted({run_id for run_id in ids if ids.count(run_id) > 1})
    if repeated:
        raise ValueError(f"{path} lists a run id twice: {', '.join(repeated)}")
    return entries


def read_entry(path: Path, item: object) -> Entry:
    if not isinstance(item, dict) or not {"id", "config"} <= set(item) <= {"id", "config", "set"}:
        raise ValueError(f"{path}: a run has `id`, `config` and optionally `set`, not {item!r}")
    run_id, config, assignments = item["id"], item["config"], item.get("set", [])
    if not is_safe_id(run_id):
        raise ValueError(
            f"{path}: the run id {run_id!r} is not a plain folder name of its own "
            "(letters, digits, '_', '-' and inner dots)"
        )
    if not isinstance(config, str):
        raise ValueError(f"{path}: run {run_id}: config must be a file path, not {config!r}")
    if not isinstance(assignments, list) or not all(isinstance(a, str) for a in assignments):
        raise ValueError(f"{path}: run {run_id}: set must be a list of name=value texts")
    return Entry(run_id, config, assignments)


def is_safe_id(run_id: object) -> bool:
    return (
        isinstance(run_id, str)
        and SAFE_NAME.fullmatch(run_id) is not None
        and run_id.lower() not in RESERVED_IDS
        and not run_id.endswith(RESERVED_ENDINGS)
    )


def entry_setup(entry: Entry) -> Setup:
    """The run's settings as the files are now; refused unless they train on MuJoCo and
    can be tracked in MLflow."""
    setup = load_setup(REPO_ROOT / entry.config, entry.assignments)
    if setup.config.simulator != "mujoco":
        raise ValueError(
            f"run {entry.id}: {entry.config} trains on {setup.config.simulator}; a run list "
            "trains on MuJoCo only (simulator: mujoco, or a setup with parts)"
        )
    load_mlflow_module("run_tracking").check_can_track(setup.config)
    return setup


def create_manifest(list_file: Path, list_dir: Path, runs_dir: Path) -> Manifest:
    """Checks every run of the list, saves its settings and writes the manifest."""
    entries = read_list(list_file)
    taken = [entry.id for entry in entries if (runs_dir / entry.id).exists()]
    if taken:
        raise ValueError(f"{runs_dir} already has {', '.join(taken)}: pick new run ids")
    runs = []
    for entry in entries:
        setup = entry_setup(entry)
        start = setup.start or start_record(setup.config)
        write_atomically(list_dir / f"{entry.id}.yaml", saved_text(setup.config, start))
        runs.append(
            ListedRun(
                entry.id,
                entry.config,
                entry.assignments,
                settings_hash(setup.config),
                setup.sources,
            )
        )
    manifest = Manifest(str(list_file), now_utc(), git_sha(), runs)
    save_manifest(list_dir, manifest)
    return manifest


def save_manifest(list_dir: Path, manifest: Manifest) -> None:
    write_atomically(list_dir / MANIFEST_FILE, json.dumps(asdict(manifest), indent=2) + "\n")


def read_manifest(list_dir: Path) -> Manifest:
    path = list_dir / MANIFEST_FILE
    try:
        raw = json.loads(path.read_text())
        runs = [ListedRun(**run) for run in raw.pop("runs")]
        manifest = Manifest(runs=runs, **raw)
    except (TypeError, KeyError, AttributeError, ValueError) as error:
        raise ValueError(f"{path} is not a run list manifest: {error!r}") from error
    if manifest.format != MANIFEST_FORMAT:
        raise ValueError(f"{path} has format {manifest.format}, not {MANIFEST_FORMAT}")
    return manifest


def check_unchanged(list_file: Path, list_dir: Path, manifest: Manifest) -> None:
    """Raises ValueError naming every way the list or a run's settings differ from what
    the manifest fixed."""
    entries = read_list(list_file)
    listed, asked = [run.id for run in manifest.runs], [entry.id for entry in entries]
    changes = [] if listed == asked else [f"the runs were {listed}, now {asked}"]
    by_id = {entry.id: entry for entry in entries}
    for run in manifest.runs:
        entry = by_id.get(run.id)
        if entry is None:
            continue
        if entry.config != run.config:
            changes.append(f"run {run.id}: config {run.config} -> {entry.config}")
        if entry.assignments != run.assignments:
            changes.append(f"run {run.id}: set {run.assignments} -> {entry.assignments}")
        setup = entry_setup(entry)
        if settings_hash(setup.config) != run.settings_hash:
            lines = setting_changes(list_dir / f"{run.id}.yaml", run.sources, setup)
            changes += [f"run {run.id}: {line}" for line in lines]
    if changes:
        raise ValueError(
            f"{list_file} is not what {list_dir / MANIFEST_FILE} was made from:\n  "
            + "\n  ".join(changes)
            + "\nPut it back, or train the changes as a list with another name and new run ids."
        )


def setting_changes(saved_file: Path, old_sources: dict[str, str], now: Setup) -> list[str]:
    """`name: old -> new (preset or flag)` for each setting of `now` that differs from
    the ones saved in `saved_file`."""
    raw = yaml.safe_load(saved_file.read_text())
    saved_config, _ = read_saved(saved_file, raw)
    lines = []
    for line in diff_lines(Setup(saved_file, saved_config, raw), now):
        name = line.partition(":")[0]
        source = now.sources.get(name) or old_sources.get(name)
        lines.append(line if source is None else f"{line} ({source})")
    differing = differing_settings(saved_config, now.config)
    return lines + [f"{name} changed" for name in WHOLE_TEXTS if name in differing]


@contextlib.contextmanager
def list_lock(list_dir: Path) -> Iterator[None]:
    """Holds the list, so two commands never train it at once. The system lets go when
    the process ends, however it ends."""
    list_dir.mkdir(parents=True, exist_ok=True)
    with (list_dir / "lock").open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(f"another run_list is training {list_dir.name}") from error
        yield


def saved_steps(run_dir: Path) -> int:
    """The step count of the run's resume point, 0 if it has none."""
    path = run_dir / "latest" / STATE_FILE
    return int(json.loads(path.read_text())["steps"]) if path.is_file() else 0


def train_listed(
    manifest: Manifest, run: ListedRun, list_dir: Path, runs_dir: Path, minutes: float
) -> None:
    """Trains or resumes `run` for at most `minutes`, keeping the manifest up to date. A
    run that fails is marked and does not raise."""
    run_dir = runs_dir / run.id
    run.error = None
    # Never train into a folder this list did not make.
    if run.state == "pending" and run_dir.exists():
        run.error = f"{run_dir} was made by something else; move it away or use a new list"
        log.error(f"run {run.id}: {run.error}")
        save_manifest(list_dir, manifest)
        return
    run.state = "running"
    run.starts.append({"utc": now_utc(), "commit": git_sha()})
    save_manifest(list_dir, manifest)
    recover_checkpoint(run_dir / "latest")
    argv = ["--config", str(list_dir / f"{run.id}.yaml"), "--run-id", run.id]
    argv += ["--runs-dir", str(runs_dir), "--mlflow", str(runs_dir.parent / "mlruns")]
    argv += ["--max-minutes", str(minutes)]
    if (run_dir / "latest").is_dir():
        argv.append("--resume")
    try:
        state = train(argv)
    except KeyboardInterrupt:
        run.state, run.steps = "stopped", saved_steps(run_dir)
        save_manifest(list_dir, manifest)
        raise
    # One run's failure, whatever it is, must not cost the night's other runs.
    except (Exception, SystemExit) as error:
        log.exception(f"run {run.id} failed")
        run.state, run.error = "failed", f"{type(error).__name__}: {error}"
        run.steps = saved_steps(run_dir)
    else:
        run.steps = state.steps
        run.state = "finished" if state.steps >= state.total_steps else "stopped"
        run.finished_utc = now_utc() if run.state == "finished" else None
    save_manifest(list_dir, manifest)


def train_list(list_file: Path, runs_dir: Path, max_minutes: float) -> Manifest:
    """Trains every unfinished run of the list until the time limit; returns how each
    ended. Raises ValueError or OSError if the list cannot be trained as it stands."""
    if not SAFE_NAME.fullmatch(list_file.stem):
        raise ValueError(f"{list_file}: name the list file with letters, digits, '_' and '-'")
    list_dir = runs_dir / LISTS_DIR / list_file.stem
    with list_lock(list_dir):
        if (list_dir / MANIFEST_FILE).is_file():
            manifest = read_manifest(list_dir)
            check_unchanged(list_file, list_dir, manifest)
        else:
            manifest = create_manifest(list_file, list_dir, runs_dir)
        if git_sha() != manifest.commit:
            log.warning(
                f"the list was made on commit {manifest.commit}, this is {git_sha()}: "
                "the code may differ"
            )
        deadline = time.monotonic() + 60.0 * max_minutes
        for run in manifest.runs:
            if run.state == "finished":
                continue
            minutes_left = (deadline - time.monotonic()) / 60.0
            if minutes_left <= 0.0:
                break
            train_listed(manifest, run, list_dir, runs_dir, minutes_left)
            # The time limit or Ctrl-C: the next run must not start.
            if run.state == "stopped":
                break
    return manifest


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Train a list of runs, one after another.")
    parser.add_argument("--list", type=Path, required=True, help="YAML list of runs")
    parser.add_argument(
        "--max-minutes", type=positive_number, required=True, help="training time for the list"
    )
    parser.add_argument(
        "--runs-dir", type=Path, default=shared_runs_folder(), help=argparse.SUPPRESS
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Trains the list; returns 1 if a run failed."""
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        manifest = train_list(args.list, args.runs_dir.resolve(), args.max_minutes)
    except KeyboardInterrupt:
        print("interrupted: run the same command again to carry on", file=sys.stderr)
        return 130
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"run list not trained: {error}") from error
    for run in manifest.runs:
        why = "" if run.error is None else f": {run.error}"
        print(f"{run.id}: {run.state}, {run.steps} steps{why}")
    if any(run.state != "finished" for run in manifest.runs):
        print("run the same command again to carry on")
    return int(any(run.error is not None for run in manifest.runs))


if __name__ == "__main__":
    sys.exit(main())

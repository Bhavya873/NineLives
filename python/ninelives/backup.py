"""Copies the training runs and the MLflow store to a folder of your choice, and puts them
back (docs/TRAINING.md).

    python -m ninelives.backup save
    python -m ninelives.backup restore <folder>/ninelives-<time> [--to <other folder>]

`runs/backup.toml` (in the git-ignored `runs/` of the main checkout) names the folder:
`folder = "/Volumes/<drive>/ninelives"`. Each `save` makes a new `ninelives-<time>/` there
with `runs/`, `mlruns/` (if there is one), their checksums (`SHA256SUMS`, which
`shasum -a 256 -c` reads) and where they came from (`backup.json`). No source file or older
backup is ever deleted, and `restore` never overwrites a file.
"""

import argparse
import hashlib
import json
import logging
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from ninelives.run_storage import shared_runs_folder
from ninelives.safe_files import sync, write_atomically

log = logging.getLogger(__name__)

SETTINGS_FILE = "backup.toml"
SUMS_FILE = "SHA256SUMS"
ORIGIN_FILE = "backup.json"
# The MLflow store: copied with SQLite's backup call, without the files SQLite keeps
# beside it.
STORE_FILE = "mlflow.db"
SQLITE_SIDE_FILES = tuple(STORE_FILE + ending for ending in ("-wal", "-shm", "-journal"))
# Folders in the home folder that macOS or a cloud drive may sync away.
SYNCED_FOLDERS = ("Library/Mobile Documents", "Library/CloudStorage", "Desktop", "Documents")
# Linux's `mount` does not mark local drives, so its network file systems are named.
NETWORK_TYPES = ("nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "davfs", "9p", "ceph")
MOUNT_LINE = re.compile(r"(.*?) on (.*?)(?: type (\S+))? \((.*)\)")
CHUNK_BYTES = 1 << 20


@dataclass(frozen=True)
class Mount:
    device: str
    point: Path
    # The file system type and the mount options.
    flags: tuple[str, ...]


def source_folders(runs_dir: Path) -> dict[str, Path]:
    """What a backup holds, by its folder name in the copy."""
    return {"runs": runs_dir, "mlruns": runs_dir.parent / "mlruns"}


def read_mounts() -> list[Mount]:
    """The mounted file systems, as the `mount` command lists them."""
    text = subprocess.run(["mount"], capture_output=True, text=True, check=True).stdout
    mounts = []
    for line in text.splitlines():
        found = MOUNT_LINE.fullmatch(line)
        if found is None:
            continue
        device, point, kind, options = found.groups()
        flags = tuple(option.strip() for option in options.split(","))
        mounts.append(Mount(device, Path(point), flags if kind is None else (kind, *flags)))
    return mounts


def mount_of(path: Path, mounts: list[Mount]) -> Mount:
    holding = [mount for mount in mounts if path.is_relative_to(mount.point)]
    if not holding:
        raise ValueError(f"cannot tell which drive {path} is on, so it is not used")
    return max(holding, key=lambda mount: len(mount.point.parts))


def is_local(mount: Mount, system: str) -> bool:
    if system == "Darwin":
        return "local" in mount.flags
    return not set(mount.flags) & set(NETWORK_TYPES)


def is_within(path: Path, folder: Path) -> bool:
    """Whether `path` is `folder` or inside it, whatever case or link spells either."""
    return folder.exists() and any(part.samefile(folder) for part in (path, *path.parents))


def check_folder(folder: Path, runs_dir: Path) -> Path:
    """`folder` with its links resolved; raises ValueError if a backup must not go there."""
    if not folder.is_dir():
        raise ValueError(
            f"{folder} is not a folder: plug the drive in, or make the folder. Nothing copied"
        )
    resolved = folder.resolve()
    for source in source_folders(runs_dir).values():
        if is_within(resolved, source):
            raise ValueError(f"{folder} is inside {source}, which is what is being backed up")
    for name in SYNCED_FOLDERS:
        if is_within(resolved, Path.home() / name):
            raise ValueError(
                f"{folder} is in ~/{name}, which iCloud or a cloud drive may sync: pick a "
                "drive of your own, such as a USB drive"
            )
    mount = mount_of(resolved, read_mounts())
    if not is_local(mount, platform.system()):
        raise ValueError(f"{folder} is on a network drive ({mount.device}): pick a local one")
    return resolved


def backup_folder(runs_dir: Path) -> Path:
    """The folder `runs/backup.toml` names, checked."""
    settings = runs_dir / SETTINGS_FILE
    how = f'write this line into {settings}: folder = "/Volumes/<your USB drive>/<folder>"'
    if not settings.is_file():
        raise ValueError(f"no backup folder is set, so nothing was copied; {how}")
    try:
        values = tomllib.loads(settings.read_text())
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"{settings} is not TOML ({error}); {how}") from error
    named = values.get("folder")
    if set(values) != {"folder"} or not isinstance(named, str) or not named:
        raise ValueError(f"{settings} must name one thing, the folder; {how}")
    folder = Path(named).expanduser()
    if not folder.is_absolute():
        raise ValueError(f"{settings}: the folder must be a full path, not {named!r}")
    return check_folder(folder, runs_dir)


def on_same_disk(folder: Path, runs_dir: Path) -> bool:
    """Whether the two share a volume or a physical disk (macOS's /dev/diskN)."""
    if folder.stat().st_dev == runs_dir.stat().st_dev:
        return True
    mounts = read_mounts()
    one, other = (
        re.match(r"/dev/disk\d+", mount_of(path.resolve(), mounts).device)
        for path in (folder, runs_dir)
    )
    return one is not None and other is not None and one[0] == other[0]


def source_files(runs_dir: Path) -> dict[str, tuple[Path, int, int]]:
    """Every file to copy by its name in the backup, with its size and time of change."""
    files = {}
    for name, root in source_folders(runs_dir).items():
        # MLflow is optional, so `mlruns/` may never have been made.
        if not root.exists():
            continue
        for folder, folders, names in os.walk(root, onerror=raise_error):
            for entry in (*folders, *names):
                if (Path(folder) / entry).is_symlink():
                    raise ValueError(
                        f"{Path(folder) / entry} is a link; a backup copies real files only"
                    )
            for file_name in names:
                path = Path(folder) / file_name
                if file_name in SQLITE_SIDE_FILES or path == runs_dir / SETTINGS_FILE:
                    continue
                status = path.stat()
                relative = (PurePosixPath(name) / path.relative_to(root)).as_posix()
                files[relative] = (path, status.st_size, status.st_mtime_ns)
    return files


def raise_error(error: OSError) -> None:
    raise error


def file_sum(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def copy_bytes(source: Path, target: Path) -> str:
    """Copies `source` to `target` on the drive; returns the sum of what was read."""
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with source.open("rb") as reader, target.open("wb") as writer:
        while chunk := reader.read(CHUNK_BYTES):
            digest.update(chunk)
            writer.write(chunk)
    sync(target)
    return digest.hexdigest()


def copy_store(source: Path, target: Path) -> str:
    """`copy_bytes` of a consistent snapshot of the SQLite database `source`."""
    with tempfile.TemporaryDirectory() as folder:
        snapshot = Path(folder) / STORE_FILE
        with closing(sqlite3.connect(source)) as store, closing(sqlite3.connect(snapshot)) as copy:
            store.backup(copy)
            found = copy.execute("PRAGMA integrity_check").fetchone()[0]
        if found != "ok":
            raise ValueError(f"{source} is damaged ({found}); nothing was saved")
        return copy_bytes(snapshot, target)


def read_sums(backup: Path) -> dict[str, str]:
    """The checksum of each file of the backup, by name; refuses names outside it."""
    path = backup / SUMS_FILE
    if not path.is_file():
        raise ValueError(f"{backup} is not a finished backup: it has no {SUMS_FILE}")
    sums = {}
    for line in path.read_text(errors="replace").splitlines():
        digest, _, name = line.partition("  ")
        parts = PurePosixPath(name).parts
        inside = name == ORIGIN_FILE or (
            parts[:1] in (("runs",), ("mlruns",)) and ".." not in parts
        )
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not inside:
            raise ValueError(f"{path} is damaged: {line!r}")
        sums[name] = digest
    if ORIGIN_FILE not in sums:
        raise ValueError(f"{path} is damaged: it does not list {ORIGIN_FILE}")
    return sums


def damaged_files(backup: Path) -> list[str]:
    """The files of the backup that are missing or do not match their checksum."""
    return [
        name
        for name, digest in read_sums(backup).items()
        if not (backup / name).is_file() or file_sum(backup / name) != digest
    ]


def write_copy(runs_dir: Path, files: dict[str, tuple[Path, int, int]], copy: Path) -> None:
    """Fills the folder `copy` with `files`, their checksums and origin, and reads it all
    back."""
    sums = {}
    for name, (path, _, _) in files.items():
        copier = copy_store if path.name == STORE_FILE else copy_bytes
        sums[name] = copier(path, copy / name)
    if source_files(runs_dir) != files:
        raise ValueError("a file changed during the copy: stop training, then save again")
    folders = {name: str(path) for name, path in source_folders(runs_dir).items()}
    origin = {"created_utc": datetime.now(UTC).isoformat(), "folders": folders}
    write_atomically(copy / ORIGIN_FILE, json.dumps(origin, indent=2) + "\n")
    sums[ORIGIN_FILE] = file_sum(copy / ORIGIN_FILE)
    lines = "".join(f"{digest}  {name}\n" for name, digest in sums.items())
    write_atomically(copy / SUMS_FILE, lines)
    damaged = damaged_files(copy)
    if damaged:
        raise ValueError(f"the copy does not match its source: {', '.join(damaged)}")


def save(runs_dir: Path) -> Path:
    """Backs up into a new folder of the chosen one; returns it."""
    folder = backup_folder(runs_dir)
    files = source_files(runs_dir)
    if not files:
        raise ValueError(f"there is nothing to back up in {runs_dir}")
    for root in source_folders(runs_dir).values():
        if not root.exists():
            log.info(f"there is no {root}, so the backup holds none")
    needed = sum(size for _, size, _ in files.values())
    free = shutil.disk_usage(folder).free
    if needed > free:
        raise ValueError(f"{folder} has {free:,} bytes free and the backup needs {needed:,}")
    if on_same_disk(folder, runs_dir):
        log.warning(
            f"warning: {folder} is on the same disk as {runs_dir}, so this backup does not "
            "survive that disk"
        )
    target = folder / f"ninelives-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}"
    partial = target.with_name(f"{target.name}.partial")
    partial.mkdir()
    try:
        write_copy(runs_dir, files, partial)
    except BaseException:
        # Only this unfinished copy: it would look like a backup and take up the drive.
        shutil.rmtree(partial)
        raise
    partial.rename(target)
    sync(folder)
    log.info(f"saved {len(files)} files ({needed:,} bytes) to {target}")
    return target


def restore(backup: Path, to: Path | None = None) -> dict[str, Path]:
    """Puts the backup's `runs/` and `mlruns/` back where they were, or into `to`. Files
    already there and the same are left; if any differs, nothing is copied."""
    damaged = damaged_files(backup)
    if damaged:
        raise ValueError(f"{backup} is damaged, so nothing was restored: {', '.join(damaged)}")
    sums = read_sums(backup)
    try:
        origin = json.loads((backup / ORIGIN_FILE).read_text())["folders"]
        original = {name: Path(origin[name]) for name in ("runs", "mlruns")}
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{backup / ORIGIN_FILE} is not a backup's origin: {error!r}") from error
    folders = original if to is None else source_folders(to.resolve() / "runs")
    if f"mlruns/{STORE_FILE}" in sums and folders["mlruns"] != original["mlruns"]:
        log.warning(
            f"warning: {STORE_FILE} holds full paths, so it only works at {original['mlruns']}"
        )
    targets = {
        name: folders[PurePosixPath(name).parts[0]] / PurePosixPath(*PurePosixPath(name).parts[1:])
        for name in sums
        if name != ORIGIN_FILE
    }
    differing = [
        str(target)
        for name, target in targets.items()
        if target.exists() and file_sum(target) != sums[name]
    ]
    # SQLite would apply an old log file to the restored database.
    differing += [
        str(target.with_name(side))
        for target in targets.values()
        if target.name == STORE_FILE and not target.exists()
        for side in SQLITE_SIDE_FILES
        if target.with_name(side).exists()
    ]
    if differing:
        raise ValueError(
            "nothing was restored, since restoring never overwrites; move these away first: "
            + ", ".join(differing)
        )
    missing = {name: target for name, target in targets.items() if not target.exists()}
    for name, target in missing.items():
        partial = target.with_name(f"{target.name}.restoring")
        if copy_bytes(backup / name, partial) != sums[name] or file_sum(partial) != sums[name]:
            raise ValueError(f"{target} did not copy intact; run the restore again")
        partial.rename(target)
    log.info(f"restored {len(missing)} files ({len(targets) - len(missing)} were there already)")
    return folders


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Back up the training runs, or restore them.")
    parser.add_argument(
        "--runs-dir", type=Path, default=shared_runs_folder(), help=argparse.SUPPRESS
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("save", help="copy runs/ and mlruns/ to the folder in backup.toml")
    command = commands.add_parser("restore", help="copy a backup back")
    command.add_argument("backup", type=Path, help="a ninelives-<time> folder")
    command.add_argument("--to", type=Path, help="restore into this folder instead")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if args.command == "save":
            save(args.runs_dir.resolve())
        else:
            restore(args.backup, args.to)
    except (OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Shows the space recorded runs and their tables take, and deletes what it is told to
(docs/run-analysis.md).

    python -m ninelives.run_space                      # use, limit and what could go
    ... --keep recordings/pd_A_realistic/seed_8.mcap   # never offer it again
    ... --unkeep <name>
    ... --delete tables/<batch> recordings/<folder>    # only what the list offers

Only `recordings/` and `tables/` under the storage root are looked at. The keep marks are
in `keep.json` there: a recording, a folder of recordings or a table batch. A kept run also
protects the batches whose tables hold it, and a kept batch the recordings it names.
"""

import argparse
import json
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from ninelives.run_storage import RunStorage, load_storage

log = logging.getLogger(__name__)

KEEP_FILE = "keep.json"
UNFINISHED = "unfinished: check that nothing is writing it"


@dataclass(frozen=True)
class Item:
    """Files that are deleted together, named by their place under the root."""

    name: str
    files: tuple[Path, ...]
    note: str = ""

    @property
    def size(self) -> int:
        return sum(path.stat().st_size for path in self.files)


def name_of(path: Path, storage: RunStorage) -> str:
    """A file's or folder's name: its path from the root."""
    return path.relative_to(storage.root).as_posix()


def files_under(folder: Path) -> list[Path]:
    """Every file below `folder`, following no links to other folders."""
    return sorted(Path(parent) / name for parent, _, names in os.walk(folder) for name in names)


def recording_folders(storage: RunStorage) -> dict[Path, list[Path]]:
    """Each folder of recordings and its MCAP files, finished or not."""
    folders: dict[Path, list[Path]] = {}
    for path in files_under(storage.recordings):
        if path.name.endswith((".mcap", ".mcap.partial")):
            folders.setdefault(path.parent, []).append(path)
    return folders


def table_batches(storage: RunStorage) -> dict[str, list[Path]]:
    """Each batch's table files, and each temporary file a stopped build left."""
    batches: dict[str, list[Path]] = {}
    for path in files_under(storage.tables):
        if path.suffix == ".parquet":
            batches.setdefault(f"tables/{path.stem}", []).append(path)
        elif path.suffix == ".tmp":
            batches[name_of(path, storage)] = [path]
    return batches


def recordings_in(batch: list[Path], storage: RunStorage) -> set[Path]:
    """The recordings a batch's `runs` table names."""
    named: set[Path] = set()
    for path in batch:
        if path.parent.name != "runs" or path.suffix != ".parquet":
            continue
        try:
            column = pq.read_table(path, columns=["mcap_path"]).column("mcap_path")
        except (pa.ArrowException, KeyError) as error:
            # Without it nothing says which runs the batch holds, so nothing may go.
            raise ValueError(f"cannot read {path}: {error}; move it away first") from error
        named |= {storage.root / value for value in column.to_pylist() if value is not None}
    return named


def read_marks(storage: RunStorage) -> list[str]:
    """The names marked to keep. Refuses a file it cannot read, so that nothing goes."""
    path = storage.root / KEEP_FILE
    if not path.exists():
        return []
    try:
        marks = json.loads(path.read_text())["keep"]
    except (json.JSONDecodeError, KeyError, TypeError) as error:
        raise ValueError(f'{path} is not {{"keep": [names]}}: {error!r}') from error
    if not isinstance(marks, list) or not all(isinstance(mark, str) for mark in marks):
        raise ValueError(f'{path} is not {{"keep": [names]}}')
    return marks


def write_marks(storage: RunStorage, marks: list[str]) -> None:
    """Replaces the keep marks in one step."""
    path = storage.root / KEEP_FILE
    temporary = path.with_name(f".{KEEP_FILE}.tmp")
    temporary.write_text(json.dumps({"keep": sorted(set(marks))}, indent=2) + "\n")
    temporary.replace(path)


def removable(storage: RunStorage) -> dict[str, Item]:
    """What may be deleted, by name: nothing marked to keep, or that holds a kept run."""
    marks = set(read_marks(storage))
    folders = recording_folders(storage)
    batches = table_batches(storage)
    named = {batch: recordings_in(files, storage) for batch, files in batches.items()}
    kept = {storage.root / mark for mark in marks}
    for batch in marks & set(named):
        kept |= named[batch]
    for folder, files in folders.items():
        if folder in kept:
            kept |= set(files)

    items = {}
    for folder, files in folders.items():
        free = [path for path in files if path not in kept]
        groups = [free] if len(free) == len(files) else [[path] for path in free]
        for group in groups:
            if not group:
                continue
            path = folder if len(free) == len(files) else group[0]
            partial = any(file.name.endswith(".partial") for file in group)
            name = name_of(path, storage)
            items[name] = Item(name, tuple(group), UNFINISHED if partial else "")
    for batch, files in batches.items():
        if batch not in marks and not named[batch] & kept:
            # A build publishes `runs` last, so a batch without it was stopped.
            complete = any(
                path.parent.name == "runs" and path.suffix == ".parquet" for path in files
            )
            note = "" if complete else UNFINISHED
            items[batch] = Item(batch, tuple(files), note)
    return items


def keep(storage: RunStorage, names: Sequence[str]) -> None:
    """Marks recordings, folders of them or batches to keep; refuses a name that is none."""
    folders = recording_folders(storage)
    known = set(table_batches(storage))
    for folder, files in folders.items():
        known |= {name_of(path, storage) for path in (folder, *files)}
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ValueError(f"there is no {', '.join(unknown)} under {storage.root}")
    write_marks(storage, [*read_marks(storage), *names])


def unkeep(storage: RunStorage, names: Sequence[str]) -> None:
    """Removes keep marks; refuses a name that has none."""
    marks = read_marks(storage)
    unmarked = [name for name in names if name not in marks]
    if unmarked:
        raise ValueError(f"{', '.join(unmarked)} is not marked to keep")
    write_marks(storage, [mark for mark in marks if mark not in names])


def delete(storage: RunStorage, names: Sequence[str]) -> list[Path]:
    """Deletes the named items, or nothing if any name may not go. A single recording of a
    listed folder may be named too."""
    items = removable(storage)
    for item in list(items.values()):
        for path in item.files:
            if path.is_relative_to(storage.recordings):
                name = name_of(path, storage)
                items.setdefault(name, Item(name, (path,)))
    refused = [name for name in names if name not in items]
    if refused:
        raise ValueError(
            f"will not delete {', '.join(refused)}: kept, holding a kept run, or not listed"
        )
    files = sorted({path for name in names for path in items[name].files})
    for path in files:
        path.unlink()
    for folder in {path.parent for path in files if path.is_relative_to(storage.recordings)}:
        if not any(folder.iterdir()):
            folder.rmdir()
    return files


def used_bytes(storage: RunStorage) -> int:
    """The size of everything in `recordings/` and `tables/`."""
    return sum(
        path.lstat().st_size
        for folder in (storage.recordings, storage.tables)
        for path in files_under(folder)
    )


def gigabytes(size: int) -> str:
    """A size in bytes as GB (10^9 bytes)."""
    return f"{size / 1e9:.3f} GB"


def report(storage: RunStorage) -> str:
    """The space used against the limit, the keep marks and what could go."""
    used = used_bytes(storage)
    over = used - storage.limit_bytes
    lines = [
        f"{storage.root}",
        f"used {gigabytes(used)} of {gigabytes(storage.limit_bytes)}"
        + (f", OVER by {gigabytes(over)}" if over > 0 else ""),
    ]
    lines += [f"kept: {mark}" for mark in read_marks(storage)]
    items = sorted(removable(storage).values(), key=lambda item: (-item.size, item.name))
    lines.append("could go (--delete <name>):" if items else "nothing could go")
    for item in items:
        note = f"  ({item.note})" if item.note else ""
        lines.append(f"  {gigabytes(item.size):>12}  {item.name}{note}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Show and free the space runs take.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--keep", nargs="+", metavar="NAME", help="never offer these")
    action.add_argument("--unkeep", nargs="+", metavar="NAME")
    action.add_argument("--delete", nargs="+", metavar="NAME", help="delete these")
    parser.add_argument("--root", type=Path, help="overrides configs/run_storage.toml's root")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        storage = load_storage(root=args.root)
        if args.keep:
            keep(storage, args.keep)
        elif args.unkeep:
            unkeep(storage, args.unkeep)
        elif args.delete:
            log.info(f"deleted {len(delete(storage, args.delete))} files")
        else:
            log.info(report(storage))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

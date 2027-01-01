"""Writing files so that a stopped machine leaves the old one or the new one, never a
part."""

import fcntl
import os
from pathlib import Path


def sync(path: Path) -> None:
    """Returns once the file or folder at `path` is on the drive."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        # On macOS fsync stops at the drive's cache; F_FULLFSYNC empties that too.
        full_sync = getattr(fcntl, "F_FULLFSYNC", None)
        if full_sync is None:
            os.fsync(descriptor)
        else:
            fcntl.fcntl(descriptor, full_sync)
    finally:
        os.close(descriptor)


def write_atomically(path: Path, text: str) -> None:
    """Replaces `path` with `text` in one step, making its folder if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.partial")
    partial.write_text(text)
    sync(partial)
    partial.replace(path)
    sync(path.parent)

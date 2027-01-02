"""Where `ninelives_mujoco` is found: PYTHONPATH first, then this checkout's build. And the two
lock files, which must hold the same packages.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import ninelives_sim

REPO = Path(__file__).resolve().parents[2]
# Loads the module as eval does, with another folder in the checkout's build's place.
IMPORT = """
import sys
from pathlib import Path
from ninelives import mujoco_batch
mujoco_batch.BUILT_MODULE_DIR = Path(sys.argv[1])
print(mujoco_batch._import_mujoco_module().ORIGIN)
"""


def module_in(folder: Path, source: str) -> Path:
    folder.mkdir()
    (folder / "ninelives_mujoco.py").write_text(source)
    return folder


def load(built: Path, *on_path: Path) -> subprocess.CompletedProcess[str]:
    rules = Path(ninelives_sim.__file__).resolve().parents[1]
    path = [*on_path, REPO / "python", rules]
    return subprocess.run(
        [sys.executable, "-c", IMPORT, str(built)],
        cwd=built.parent,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, path))},
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_without_a_path_to_it_the_checkouts_build_is_used(tmp_path: Path) -> None:
    built = module_in(tmp_path / "built", "ORIGIN = 'built'\n")

    done = load(built)

    assert done.stdout == "built\n", done.stderr


def test_a_module_on_pythonpath_wins(tmp_path: Path) -> None:
    built = module_in(tmp_path / "built", "ORIGIN = 'built'\n")
    chosen = module_in(tmp_path / "chosen", "ORIGIN = 'chosen'\n")

    done = load(built, chosen)

    assert done.stdout == "chosen\n", done.stderr


@pytest.mark.parametrize(
    "broken",
    ["raise ImportError('wrong ABI')\n", "import a_module_that_is_not_there\n"],
)
def test_a_broken_module_is_not_replaced_by_the_checkouts(tmp_path: Path, broken: str) -> None:
    built = module_in(tmp_path / "built", "ORIGIN = 'built'\n")
    chosen = module_in(tmp_path / "chosen", broken)

    done = load(built, chosen)

    assert done.returncode != 0
    assert done.stdout == ""
    assert "wrong ABI" in done.stderr or "a_module_that_is_not_there" in done.stderr


def pins(lock: str) -> dict[str, str]:
    text = (REPO / "python" / lock).read_text()
    return dict(re.findall(r"^([A-Za-z0-9_.-]+)==(\S+)$", text, re.MULTILINE))


def test_the_two_lock_files_differ_only_as_contributing_says() -> None:
    """A new difference goes into CONTRIBUTING.md's table, with its reason."""
    linux = pins("requirements-dev.lock")
    macos = pins("requirements-dev-macos.lock")

    assert linux.keys() == macos.keys()
    differing = {name: (macos[name], linux[name]) for name in linux if linux[name] != macos[name]}
    assert differing == {"torch": (macos["torch"], f"{macos['torch']}+cpu")}

"""Where `ninelives_mujoco` is found: PYTHONPATH first, then this checkout's build."""

import os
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
# Loads it twice where there is none, then counts the folder's entries on sys.path.
LOAD_TWICE = """
import sys
from pathlib import Path
from ninelives import mujoco_batch
mujoco_batch.BUILT_MODULE_DIR = Path(sys.argv[1])
for _ in range(2):
    try:
        mujoco_batch.load_mujoco_module()
    except ImportError as error:
        print(error)
print(sys.path.count(sys.argv[1]))
"""


def module_in(folder: Path, source: str) -> Path:
    folder.mkdir()
    (folder / "ninelives_mujoco.py").write_text(source)
    return folder


def load(built: Path, *on_path: Path, code: str = IMPORT) -> subprocess.CompletedProcess[str]:
    rules = Path(ninelives_sim.__file__).resolve().parents[1]
    path = [*on_path, REPO / "python", rules]
    return subprocess.run(
        [sys.executable, "-c", code, str(built)],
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


def test_a_module_that_is_nowhere_is_reported_with_how_to_build_it(tmp_path: Path) -> None:
    done = load(tmp_path / "never_built", code=LOAD_TWICE)

    first, second, entries = done.stdout.splitlines()
    assert "build it with scripts/install.sh" in first
    assert "No module named 'ninelives_mujoco'" in first
    assert second == first
    assert entries == "1"

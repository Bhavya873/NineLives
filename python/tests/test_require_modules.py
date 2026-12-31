"""NINELIVES_REQUIRE_MODULES (conftest.py): a missing module fails instead of skipping."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).parent


def run_drop_tests(
    tmp_path: Path, setting: str | None, error: str = "ModuleNotFoundError"
) -> subprocess.CompletedProcess[str]:
    """pytest on a file that skips without ninelives_mujoco, with that module hidden."""
    (tmp_path / "ninelives_mujoco.py").write_text(
        f"raise {error}('hidden by the test', name='ninelives_mujoco')\n"
    )
    env = {key: value for key, value in os.environ.items() if key != "NINELIVES_REQUIRE_MODULES"}
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), env.get("PYTHONPATH", "")])
    if setting is not None:
        env["NINELIVES_REQUIRE_MODULES"] = setting
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-rs", "test_mujoco_drop.py"],
        cwd=TESTS_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_without_the_setting_a_hidden_module_skips(tmp_path: Path) -> None:
    result = run_drop_tests(tmp_path, None)

    assert result.returncode == pytest.ExitCode.NO_TESTS_COLLECTED, result.stdout + result.stderr
    assert "1 skipped" in result.stdout


@pytest.mark.parametrize("error", ["ModuleNotFoundError", "ImportError"])
def test_with_the_setting_a_missing_or_broken_module_fails_by_name(
    tmp_path: Path, error: str
) -> None:
    result = run_drop_tests(tmp_path, "1", error)

    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
    assert "cannot import: ninelives_mujoco (hidden by the test)" in result.stderr


def test_any_other_value_of_the_setting_is_refused(tmp_path: Path) -> None:
    result = run_drop_tests(tmp_path, "yes")

    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert "must be 1 or unset, not 'yes'" in result.stderr

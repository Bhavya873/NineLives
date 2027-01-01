"""Settings for the whole test folder. With NINELIVES_REQUIRE_MODULES=1, as in CI's pytest
jobs, a module that tests would skip without stops pytest instead.
"""

import importlib
import os

import pytest

SETTING = "NINELIVES_REQUIRE_MODULES"
# The modules that tests `pytest.importorskip` because not every machine has them.
MODULES = ("ninelives_mujoco", "mcap_protobuf", "mlflow")


def pytest_configure() -> None:
    value = os.environ.get(SETTING)
    if value is None:
        return
    if value != "1":
        raise pytest.UsageError(f"{SETTING} must be 1 or unset, not {value!r}")
    problems = []
    for name in MODULES:
        try:
            importlib.import_module(name)
        except ImportError as error:
            problems.append(f"{name} ({error})")
    if problems:
        raise pytest.UsageError(f"{SETTING}=1, but cannot import: {'; '.join(problems)}")

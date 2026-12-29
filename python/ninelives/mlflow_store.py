"""Where the local MLflow store is, and how to import the modules that use it. MLflow is
optional, so train, export and promote import those modules only when they need the store.
"""

import importlib
import os
from types import ModuleType

from ninelives.sim_config import REPO_ROOT

DEFAULT_STORE_DIR = REPO_ROOT / "mlruns"


def load_mlflow_module(name: str) -> ModuleType:
    """Imports `ninelives.<name>`, a module that needs MLflow; exits with the install
    command if a package is missing."""
    # Read when mlflow is imported. Its usage reports would leave this machine.
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    try:
        return importlib.import_module(f"ninelives.{name}")
    except ModuleNotFoundError as error:
        raise SystemExit(
            f'MLflow tracking needs {error.name}: pip install -e "python[tracking]"'
        ) from error

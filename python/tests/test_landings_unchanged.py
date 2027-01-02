"""Scoring clean landings changed no landing: PD on MuJoCo still succeeds and crashes on the
runs it did before, with the same physics_hash. The runs were saved from the build before
the score. Floats differ between platforms and MuJoCo versions, so it skips on another
one. Needs the C++ build (CONTRIBUTING.md)."""

import json
import platform
from pathlib import Path

import pytest

from ninelives.eval import evaluate

pytest.importorskip("ninelives_mujoco")

import mujoco  # noqa: E402

BEFORE = json.loads(
    (Path(__file__).parent / "data" / "pd_landings_before_clean_score.json").read_text()
)


@pytest.mark.parametrize("stage", ["A", "F"])
def test_pd_lands_and_crashes_as_it_did_before_clean_landings(stage: str):
    here = (f"{platform.system()}-{platform.machine()}", mujoco.__version__)
    if here != (BEFORE["platform"], BEFORE["mujoco_version"]):
        pytest.skip(f"saved on {BEFORE['platform']} with MuJoCo {BEFORE['mujoco_version']}")
    saved = BEFORE["stages"][stage]

    report = evaluate("pd", stage, "realistic", len(saved["runs"]), 0, simulator="mujoco")

    assert len(saved["runs"]) == 1000
    assert report["physics_hash"] == saved["physics_hash"]
    flown = [[run["success"], run["crash_cause"]] for run in report["episodes"]]
    assert flown == saved["runs"]

"""The ONNX parity report (SPEC §9.12): a real run on the shipped policy, its difference
arithmetic and the observations it is made on."""

import json
import math
from pathlib import Path

import numpy as np
import pytest
from policy_helpers import OBS_DIM

from ninelives.onnx_parity import (
    PARITY_TOLERANCE,
    action_differences,
    collect_observations,
    main,
    sim_config,
)
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives_sim import text_hash


def test_the_report_on_the_shipped_policy_matches_rust(tmp_path):
    before = DEFAULT_POLICY_PATH.read_bytes()
    out = tmp_path / "reports" / "onnx_parity.json"

    main(["--out", str(out)])

    text = out.read_text()
    report = json.loads(text)
    assert report["observations"]["count"] == 10_000
    assert report["observations"]["how"]
    largest, mean = report["largest_action_difference"], report["mean_action_difference"]
    assert math.isfinite(largest) and math.isfinite(mean)
    assert 0 <= mean <= largest < PARITY_TOLERANCE
    assert report["timed_batches"] * report["batch_size"] == 10_000
    assert report["median_batch_ms"] > 0
    assert report["policy_hash"] == text_hash([before.decode()])
    assert all(report[key] for key in ("physics_hash", "controller_config_hash", "git_sha"))
    assert DEFAULT_POLICY_PATH.read_bytes() == before
    assert str(Path.home()) not in text


def test_differences_are_absolute_largest_and_mean():
    first = np.float32([[0.0, 0.5], [0.25, -1.0]])
    second = np.float32([[0.0, 0.25], [0.25, -0.25]])

    assert action_differences(first, second) == (0.75, 0.25)


def test_actions_of_different_shapes_are_refused():
    with pytest.raises(ValueError, match="differ in shape"):
        action_differences(np.zeros((2, 10)), np.zeros((1, 10)))


def test_the_observations_are_the_same_every_time():
    policy_json = DEFAULT_POLICY_PATH.read_text()

    first = collect_observations(sim_config(), policy_json)
    second = collect_observations(sim_config(), policy_json)

    assert first.shape == (10_000, OBS_DIM)
    assert first.dtype == np.float32
    assert np.array_equal(first, second)
    assert len(np.unique(first, axis=0)) > 9_000

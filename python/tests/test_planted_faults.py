"""The planted faults (docs/run-analysis.md): a stuck nozzle and a turned car are found and
named on a few seeds. Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the
MuJoCo job."""

import json
import math

import numpy as np
import pytest

from ninelives.failure_causes import load_rules
from ninelives.sim_config import REPO_ROOT
from ninelives_sim import mujoco_row_fields

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mcap_protobuf")

from ninelives.planted_faults import (  # noqa: E402
    main,
    measure,
    row_slices,
    score_stuck,
    score_turn,
    turned_placements,
)

RESULT_PATH = REPO_ROOT / "results" / "planted_faults.json"
SEEDS = 12


def test_a_turned_car_keeps_its_place_and_velocity():
    at = row_slices()
    row = np.zeros((1, sum(width for _, width in mujoco_row_fields())), np.float32)
    row[0, at["position_m"]] = (1.0, 2.0, 3.0)
    # Level, nose along +X, rolling about the nose while moving along +X.
    row[0, at["rotation_xyzw"]] = (0.0, 0.0, 0.0, 1.0)
    row[0, at["linear_velocity_m_s"]] = (10.0, -4.0, 0.0)
    row[0, at["angular_velocity_rad_s"]] = (2.0, 0.0, 0.0)
    row[0, at["air_kg"]] = 150.0

    (placed,) = turned_placements(row, np.array([math.pi / 2]), wheel_radius_m=0.5)

    half = math.sqrt(0.5)
    assert placed[:3] == pytest.approx([1.0, 2.0, 3.0])
    assert placed[3:7] == pytest.approx([0.0, half, 0.0, half])
    assert placed[7:10] == pytest.approx([10.0, -4.0, 0.0])
    # The nose now points along -Z, so the same roll is a spin about -Z.
    assert placed[10:13] == pytest.approx([0.0, 0.0, -2.0], abs=1e-6)
    assert placed[13:] == pytest.approx([150.0, 20.0])


def test_a_stuck_nozzle_is_named_misnamed_or_missed_with_the_reason():
    opened = [{"valve_opening": [1.0] * 10}]
    shut = [{"valve_opening": [0.0] * 10}]

    assert score_stuck("L_FL", opened, {"dead_nozzles": ["L_FL"]}) == ("named", None)
    assert score_stuck("L_FL", opened, {"dead_nozzles": ["L_FL", "B_L"]}) == ("misnamed", None)
    assert score_stuck("L_FL", shut, {"dead_nozzles": []}) == ("missed", "its valve never opened")


def test_a_turned_car_is_named_only_for_a_wrong_heading():
    limits = load_rules()

    def measured(heading: float | None, dead: tuple = ()) -> dict:
        return {"heading_error_at_landing_deg": heading, "dead_nozzles": list(dead)}

    assert score_turn(100, measured(90.0), limits) == ("named", None)
    assert score_turn(100, measured(5.0, ("L_FL",)), limits) == ("misnamed", None)
    assert score_turn(100, measured(5.0), limits)[0] == "missed"
    assert score_turn(None, measured(None), limits)[1].startswith("never landed")


def test_both_faults_are_found_and_named_on_a_few_seeds():
    result = measure(first_seed=28_400_000, episodes=SEEDS)

    for case in result["cases"]:
        stuck = case["stuck_nozzle"]
        assert stuck["runs"] == SEEDS
        assert stuck["named"] > SEEDS / 2 and stuck["misnamed"] == 0
        assert case["no_fault"]["stuck_nozzle_claimed"] == 0
        assert ("turned_car" in case) == (case["stage"] == "F")
        if case["stage"] == "F":
            turned = case["turned_car"]
            assert turned["runs"] == SEEDS
            assert turned["named"] > SEEDS / 2 and turned["misnamed"] == 0


def test_the_published_check_accounts_for_every_run():
    result = json.loads(RESULT_PATH.read_text())

    assert not result["git_sha"].endswith("-dirty")
    assert result["rules"] == load_rules()
    assert len(result["cases"]) == 4
    for case in result["cases"]:
        assert case["no_fault"]["runs"] == result["episodes"] == 1000
        for fault in ("stuck_nozzle", "turned_car"):
            if fault in case:
                counts = case[fault]
                total = counts["named"] + counts["misnamed"] + counts["missed"]
                assert total == counts["runs"] == result["episodes"]
                assert sum(counts["missed_because"].values()) == counts["missed"]


def test_seeds_that_cannot_be_dealt_to_the_four_nozzles_are_refused(capsys):
    with pytest.raises(SystemExit):
        main(["--episodes", "10"])

    assert "multiple of 4" in capsys.readouterr().err

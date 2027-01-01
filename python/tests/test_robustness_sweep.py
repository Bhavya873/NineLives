"""The robustness sweep: its config is checked, the failure rule is applied on made-up
scores, and a few episodes run every point on MuJoCo. The last needs the C++ build."""

import dataclasses
import json
import xml.etree.ElementTree as ET

import pytest

from ninelives import robustness_sweep as sweep
from ninelives.charts import robustness_svg


def small_config(**changes: object) -> sweep.SweepConfig:
    config = sweep.load_sweep_config()
    values = {
        "delay_control_steps": [0, 1],
        "mass_factor": [0.5, 1.0, 1.5],
        "tyre_grip_factor": [0.5, 1.0],
    }
    return dataclasses.replace(
        config,
        **{"stages": ["A"], "episodes": 100, "values": values, "stuck_nozzles": ["L_FL", "B_R"]}
        | changes,
    )


def made_up_fly(scores: dict[tuple[str, str], float]) -> sweep.Fly:
    """Success 0.8 everywhere but the (controller, change) points in `scores`."""

    def fly(stage, controller, change):
        rate = scores.get((controller, json.dumps(change)), 0.8)
        return {
            "episodes": 100,
            "success_rate": rate,
            "crash_rate": 1 - rate,
            "simulator_faults": 0,
        }

    return fly


def test_the_committed_config_loads_and_starts_at_the_asked_seed():
    config = sweep.load_sweep_config()

    assert config.first_seed == 1_600_000
    assert config.stages == ["A", "B"]
    assert len(config.stuck_nozzles) == 10


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("episodes = 1000", "episodes = 0", "episodes"),
        ('stages = ["A", "B"]', 'stages = ["C"]', "stages"),
        ("fail_drop_points = 10.0", "fail_drop_points = 0.0", "fail_drop_points"),
        ("[0, 1, 2, 3, 4, 6]", "[1, 2]", "plain value"),
        ("[0, 1, 2, 3, 4, 6]", "[0, 2, 1]", "rising"),
        ('"B_L", "B_R"]', '"TOP"]', "no nozzle"),
        ('mode = "realistic"', 'mode = "realistic"\nwind = 1', "unknown"),
    ],
)
def test_a_bad_config_is_refused_by_name(tmp_path, old, new, message):
    text = sweep.SWEEP_PATH.read_text()
    assert old in text
    path = tmp_path / "robustness.toml"
    path.write_text(text.replace(old, new))

    with pytest.raises(ValueError, match=message):
        sweep.load_sweep_config(path)


def test_a_drop_of_exactly_the_limit_counts_and_a_smaller_one_does_not():
    assert sweep.first_failure(0.8, [(1.1, 0.71), (1.2, 0.7), (1.3, 0.1)], 10.0) == 1.2
    assert sweep.first_failure(0.8, [(1.1, 0.71)], 10.0) is None


def test_each_side_is_judged_from_the_plain_car_outwards():
    config = small_config()
    scores = {
        ("pd", json.dumps({"mass_factor": 1.5})): 0.5,
        ("ai", json.dumps({"delay_steps": 1})): 0.6,
        ("hybrid", json.dumps({"stuck_nozzle": "B_R"})): 0.2,
    }

    report = sweep.sweep_report(config, "{}", made_up_fly(scores))

    found = {
        (row["controller"], row["axis"], row.get("side")): row.get(
            "fails_at", row.get("fails_with")
        )
        for row in report["failures"]
    }
    assert found[("pd", "mass_factor", "above")] == 1.5
    assert found[("pd", "mass_factor", "below")] is None
    assert found[("ai", "delay_control_steps", "above")] == 1
    assert found[("ai", "mass_factor", "above")] is None
    assert found[("hybrid", "stuck_nozzle", None)] == ["B_R"]
    assert found[("pd", "stuck_nozzle", None)] == []
    # The plain car is flown once, and stands for every axis' plain value.
    assert [p["axis"] for p in report["points"][:7]].count("plain") == 1
    assert len(report["points"]) == 3 * (1 + 1 + 2 + 1 + 2)


def test_the_provenance_is_that_of_the_code_the_run_started_with(monkeypatch):
    order = []
    monkeypatch.setattr(sweep, "provenance", lambda *_: order.append("provenance") or {})
    fly = made_up_fly({})

    sweep.sweep_report(small_config(), "{}", lambda *point: order.append("fly") or fly(*point))

    assert order[0] == "provenance"


def test_the_chart_is_an_svg_with_a_line_per_controller_and_axis():
    report = sweep.sweep_report(small_config(), "{}", made_up_fly({}))

    root = ET.fromstring(robustness_svg(report))

    lines = root.findall("{http://www.w3.org/2000/svg}polyline")
    assert len(lines) == 3 * 3


def test_the_sweep_flies_every_point_on_mujoco():
    pytest.importorskip("ninelives_mujoco")
    config = small_config(episodes=4)
    policy = (sweep.REPO_ROOT / "models" / "policy.json").read_text()

    report = sweep.sweep_report(config, policy, sweep.mujoco_fly(config, policy))

    assert report["simulator"] == "mujoco"
    assert {p["controller"] for p in report["points"]} == {"pd", "ai", "hybrid"}
    assert all(p["episodes"] == 4 for p in report["points"])


def test_a_car_mujoco_broke_stops_the_sweep_instead_of_counting_as_a_failure(
    tmp_path, monkeypatch, capsys
):
    def broken(stage, controller, change):
        return {"episodes": 100, "success_rate": 0.5, "crash_rate": 0.0, "simulator_faults": 1}

    monkeypatch.setattr(sweep, "mujoco_fly", lambda *_: broken)
    out, chart = tmp_path / "sweep.json", tmp_path / "sweep.svg"

    with pytest.raises(SystemExit):
        sweep.main(["--out", str(out), "--chart", str(chart)])

    assert "stage A pd plain=0: MuJoCo broke the car in 1 runs" in capsys.readouterr().err
    assert not out.exists() and not chart.exists()

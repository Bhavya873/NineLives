"""The outside-force sweep: its config is checked, every point is in the report, and the
committed results hold what was asked. Flies nothing."""

import json
import xml.etree.ElementTree as ET

import pytest

from ninelives import outside_force_sweep as sweep
from ninelives.charts import outside_forces_svg
from ninelives.sim_config import OutsideForces


def made_up_fly(stage: str, controller: str, forces: OutsideForces) -> dict[str, float]:
    rate = 0.8 - 0.4 * forces.strength
    return {"episodes": 1000, "success_rate": rate, "crash_rate": 1 - rate, "simulator_faults": 0}


def every_point() -> set[tuple[str, str, str, float]]:
    """Every stage and controller with no force once, and each kind at each strength."""
    return {
        (stage, controller, kind, strength)
        for stage in "ABCDEF"
        for controller in ("pd", "hybrid")
        for kind, strength in [
            ("none", 0.0),
            *[(k, s) for k in ("wind", "shoves", "both") for s in (0.25, 0.5, 0.75, 1.0)],
        ]
    }


def held(report: dict) -> list[tuple[str, str, str, float]]:
    return [(p["stage"], p["controller"], p["axis"], p["value"]) for p in report["points"]]


def test_the_report_and_its_chart_hold_every_point():
    report = sweep.sweep_report(sweep.load_sweep_config(), "{}", made_up_fly)

    assert sorted(held(report)) == sorted(every_point())
    chart = ET.fromstring(outside_forces_svg(report))
    # A line per controller in each of the 3 x 6 panels.
    assert len(chart.findall("{http://www.w3.org/2000/svg}polyline")) == 36


def test_each_kind_switches_the_other_force_off():
    flown = {kind: forces for kind, strength, forces in sweep.settings(sweep.load_sweep_config())}

    assert (flown["wind"].wind, flown["wind"].shoves) == (True, False)
    assert (flown["shoves"].wind, flown["shoves"].shoves) == (False, True)
    assert (flown["both"].wind, flown["both"].shoves) == (True, True)
    assert flown["none"].strength == 0


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('mode = "realistic"', 'mode = "sport"', "unknown mode"),
        ('"E", "F"]', '"E", "G"]', "stages"),
        ("[0.0, 0.25, 0.5, 0.75, 1.0]", "[0.25, 1.0]", "rise from 0"),
        ("[0.0, 0.25, 0.5, 0.75, 1.0]", "[0.0, 0.5, 0.25]", "rise from 0"),
        ("[0.0, 0.25, 0.5, 0.75, 1.0]", "[0.0, 1.5]", "rise from 0"),
        ("[0.0, 0.25, 0.5, 0.75, 1.0]", '[0.0, "full"]', "list of numbers"),
        ("episodes = 1000", "episodes = true", "episodes"),
        ("first_seed = 28_100_000", "first_seed = -1", "first_seed"),
        ("episodes = 1000", "episodes = 1000\nwind = 1", "unknown settings"),
        ("episodes = 1000\n", "", "lacks"),
    ],
)
def test_a_bad_config_is_refused_by_name(tmp_path, old, new, message):
    text = sweep.SWEEP_PATH.read_text()
    assert old in text
    path = tmp_path / "sweep.toml"
    path.write_text(text.replace(old, new))

    with pytest.raises(ValueError, match=f"outside force sweep config: .*{message}"):
        sweep.load_sweep_config(path)


def test_the_published_results_hold_every_point_on_the_asked_seeds():
    report = json.loads(sweep.RESULTS_PATH.read_text())

    assert report["config"]["first_seed"] == 28_100_000
    assert report["config"]["episodes"] == 1000
    assert sorted(held(report)) == sorted(every_point())
    assert {p["episodes"] for p in report["points"]} == {1000}
    assert not report["git_sha"].endswith("-dirty")
    assert sweep.CHART_PATH.read_text() == outside_forces_svg(report) + "\n"


def test_a_car_mujoco_broke_stops_the_sweep_instead_of_counting_as_a_failure(
    tmp_path, monkeypatch, capsys
):
    def broken(stage, controller, forces):
        return made_up_fly(stage, controller, forces) | {"simulator_faults": 2}

    monkeypatch.setattr(sweep, "mujoco_fly", lambda *_: broken)
    out, chart = tmp_path / "sweep.json", tmp_path / "sweep.svg"

    with pytest.raises(SystemExit):
        sweep.main(["--out", str(out), "--chart", str(chart)])

    assert "stage A pd none=0.0: MuJoCo broke the car in 2 runs" in capsys.readouterr().err
    assert not out.exists() and not chart.exists()

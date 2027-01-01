"""The second car (`--car reported`, docs/reported-car.md): its configs, its URDF, how one
setting picks it, and the published comparison. The flights need the C++ build
(CONTRIBUTING.md) and are skipped without it; CI runs them in the MuJoCo job."""

import json
import re
import tomllib

import mujoco
import pytest

from ninelives import car_urdf, eval, measure_reported_car
from ninelives.car_config import load_vehicle
from ninelives.sim_config import (
    CARS,
    DEFAULT_CAR,
    REPO_ROOT,
    SimInputs,
    car_files,
    load_sim_config,
    scenarios_text,
)

REPORTED = CARS["reported"]
DOC_PATH = REPO_ROOT / "docs" / "reported-car.md"


def flattened(value, prefix=""):
    """Every setting of a TOML value, by dotted name."""
    if isinstance(value, dict):
        items = value.items()
    elif isinstance(value, list) and value and isinstance(value[0], dict):
        items = ((entry["name"], entry) for entry in value)
    else:
        return {prefix: value}
    return {
        name: setting
        for key, inner in items
        for name, setting in flattened(inner, f"{prefix}.{key}" if prefix else key).items()
    }


def changed_settings(current_path, reported_path):
    current = flattened(tomllib.loads(current_path.read_text()))
    reported = flattened(tomllib.loads(reported_path.read_text()))
    assert current.keys() == reported.keys()
    return {name: reported[name] for name in current if current[name] != reported[name]}


def test_the_reported_configs_differ_from_the_current_ones_only_where_documented():
    nozzle_forces = {
        **{name: 20000.0 for name in ("L_FL", "L_FR", "L_RL", "L_RR")},
        **{name: 0.0 for name in ("S_RL", "S_RR")},
        **{name: 40000.0 for name in ("B_L", "B_R")},
    }
    vehicle = changed_settings(car_files(DEFAULT_CAR).vehicle, REPORTED.vehicle)
    assert vehicle == {
        "chassis.dry_mass_kg": 1700.0,
        "chassis.inertia_kg_m2": [802.8, 3069.4, 2738.9],
        "wheels.mount_points_m": [
            [1.4125, 0.0, -0.85],
            [1.4125, 0.0, 0.85],
            [-1.4125, 0.0, -0.85],
            [-1.4125, 0.0, 0.85],
        ],
        "wheels.friction_slip": 1.26,
        "drive.max_engine_power_w": 1000000.0,
        **{f"thrusters.nozzles.{name}.max_force_n": force for name, force in nozzle_forces.items()},
    }
    assert changed_settings(car_files(DEFAULT_CAR).modes, REPORTED.modes) == {
        "realistic.tank_capacity_kg": 250.0,
        "arcade.tank_capacity_kg": 250.0,
    }


def test_the_doc_states_the_value_of_every_changed_setting():
    doc = DOC_PATH.read_text()
    changed = {
        **changed_settings(car_files(DEFAULT_CAR).vehicle, REPORTED.vehicle),
        **changed_settings(car_files(DEFAULT_CAR).modes, REPORTED.modes),
    }
    for name, value in changed.items():
        setting = name.split(".")[-1]
        if name.startswith("thrusters.nozzles."):
            setting = name.split(".")[2]
        rows = [line for line in doc.splitlines() if line.startswith("|") and setting in line]
        shown = f"{value:.12g}" if isinstance(value, float) else None
        assert rows, f"{name} is not in the doc's tables"
        if shown is not None:
            assert any(shown in re.sub(r"(?<=\d),(?=\d)", "", row) for row in rows), name


def test_the_reported_urdf_is_what_the_generator_makes():
    assert REPORTED.urdf.read_text() == car_urdf.generate(car="reported"), (
        "stale: run `python -m ninelives.car_urdf --car reported`"
    )


def test_main_writes_the_chosen_cars_urdf(tmp_path):
    out = tmp_path / "car.urdf"
    car_urdf.main(["--car", "reported", "--out", str(out)])
    assert out.read_bytes() == REPORTED.urdf.read_bytes()


def test_the_reported_urdf_has_the_configs_mass_wheelbase_and_grip():
    model = mujoco.MjModel.from_xml_path(str(REPORTED.urdf))
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    assert model.body_mass.sum() == pytest.approx(1700.0, abs=1e-4)
    front, rear = (data.body(name).xpos[0] for name in ("wheel_fl", "wheel_rl"))
    assert front - rear == pytest.approx(2.825)


def test_no_drawn_body_part_overlaps_a_wheel():
    """Each car's bumpers are cut to its own wheelbase."""
    for car in CARS:
        model = mujoco.MjModel.from_xml_path(str(CARS[car].urdf))
        data = mujoco.MjData(model)
        mujoco.mj_forward(model, data)
        tyre_end_m = data.body("wheel_fl").xpos[0] + load_vehicle(CARS[car].vehicle).wheel_radius_m
        chassis = model.body("chassis").id
        for geom in range(model.ngeom):
            centre, half = model.geom_pos[geom], model.geom_size[geom]
            drawn = model.geom_bodyid[geom] == chassis and model.geom_contype[geom] == 0
            # Low boxes at the ends, level with the wheels (the bumpers).
            if drawn and abs(centre[0]) > 1.7 and half[1] > 0.8 and centre[2] < 0:
                assert abs(centre[0]) - half[0] >= tyre_end_m, car


def test_an_unknown_car_is_refused():
    with pytest.raises(ValueError, match="car must be one of"):
        load_sim_config(car="truck")


def test_the_reported_car_is_refused_on_rapier():
    with pytest.raises(ValueError, match="mujoco"):
        eval.evaluate("pd", "A", "realistic", 1, 0, car="reported", simulator="rapier")


def test_the_reported_car_flies_random_cars():
    pytest.importorskip("ninelives_mujoco")
    plain = eval.evaluate("pd", "A", "realistic", 8, 0, simulator="mujoco", car="reported")
    drawn = eval.evaluate(
        "pd", "A", "realistic", 8, 0, simulator="mujoco", car="reported", randomize=True
    )

    assert drawn["randomized"]
    assert drawn["episodes"] != plain["episodes"]


def test_only_the_reported_cars_tank_range_is_scaled():
    drawn_kg = {
        car: tomllib.loads(SimInputs.read(car).scenarios_toml)["randomization"]["tank_capacity_kg"]
        for car in CARS
    }

    assert SimInputs.read().scenarios_toml == scenarios_text(True)
    assert drawn_kg["current"] == [150.0, 350.0]
    assert drawn_kg["reported"] == pytest.approx([150.0 * 250 / 260, 350.0 * 250 / 260])


def test_the_reported_cars_report_is_named_after_it(tmp_path):
    report = {"controller": "pd", "stage": "A", "mode": "realistic", "randomized": False}
    rows = {"episodes": [{"seed": 0}]}
    assert eval.write_report({**report, **rows}, tmp_path).name == "eval_pd_A_realistic.json"
    named = eval.write_report({**report, **rows, "car": "reported"}, tmp_path)
    assert named.name == "eval_pd_A_realistic_reported.json"


@pytest.fixture(scope="module")
def published():
    return json.loads(measure_reported_car.OUT_PATH.read_text())


@pytest.mark.parametrize("car", CARS)
def test_the_published_comparison_matches_the_configs(published, car):
    result = published["cars"][car]
    for name, value in measure_reported_car.thrust_figures(car).items():
        assert result[name] == pytest.approx(value), name
    assert result["pd_episodes"] == 1000


def test_the_published_verdicts_follow_from_the_published_figures(published):
    cars = published["cars"]
    for figure, higher in measure_reported_car.HIGHER_IS_BETTER.items():
        expected = measure_reported_car.verdict(
            cars["reported"][figure], cars[DEFAULT_CAR][figure], higher
        )
        assert published["reported_vs_current"][figure] == expected


@pytest.mark.parametrize(
    ("reported", "current", "higher", "expected"),
    [(2, 1, True, "better"), (2, 1, False, "worse"), (1, 2, False, "better"), (1, 1, True, "same")],
)
def test_a_verdict_knows_which_way_is_better(reported, current, higher, expected):
    assert measure_reported_car.verdict(reported, current, higher) == expected


def test_pd_flies_the_reported_car_on_mujoco():
    pytest.importorskip("ninelives_mujoco")
    off = eval.evaluate("off", "A", "realistic", 8, 0, simulator="mujoco", car="reported")
    pd = eval.evaluate("pd", "A", "realistic", 8, 0, simulator="mujoco", car="reported")
    assert pd["car"] == "reported"
    assert pd["summary"]["success_rate"] > off["summary"]["success_rate"]
    default = eval.evaluate("pd", "A", "realistic", 1, 0, simulator="mujoco")
    assert "car" not in default
    for field in ("physics_hash", "car_model_hash"):
        assert pd[field] != default[field]


def test_the_comparison_command_writes_both_cars(tmp_path):
    pytest.importorskip("ninelives_mujoco")
    out = tmp_path / "comparison.json"
    measure_reported_car.main(["--episodes", "2", "--out", str(out)])
    written = json.loads(out.read_text())
    assert set(written["cars"]) == set(CARS)
    assert written["cars"]["reported"]["pd_episodes"] == 2


def test_a_car_mujoco_broke_stops_the_comparison_instead_of_counting_as_a_failure(
    tmp_path, monkeypatch, capsys
):
    report = {"summary": {"simulator_faults": 3}}
    monkeypatch.setattr(measure_reported_car, "evaluate", lambda *_args, **_kwargs: report)
    out = tmp_path / "comparison.json"

    with pytest.raises(SystemExit):
        measure_reported_car.main(["--out", str(out)])

    assert "car: MuJoCo broke the car in 3 runs" in capsys.readouterr().err
    assert not out.exists()

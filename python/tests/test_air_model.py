"""The second air model from the command line and training setups (`--air pressure`,
docs/reported-car.md): where it can be chosen, what it does to the hashes and recordings,
what the published comparison holds, and that every number of it has a source. The C++
build's tests check its physics; the flights here need that build and are skipped without
it."""

import json
import re
import tomllib

import pytest
import yaml

from ninelives import eval, measure_air_model, physics_fingerprint, provenance, run_tables
from ninelives.fingerprint import PhysicsFingerprint
from ninelives.recording import EARLIER_DEFAULTS, RecordRequest, read_baseline
from ninelives.setup_loader import load_setup
from ninelives.sim_config import CARS, SimInputs, load_sim_config
from ninelives.toml_edit import set_toml_value
from ninelives_sim import BatchedSim, run_eval

CONFIG_PATH = CARS["reported"].pressure_air


def physics_hash(inputs):
    return provenance.provenance(load_sim_config(inputs=inputs), None)["physics_hash"]


def with_modes_value(inputs, path, value):
    return SimInputs(
        **{**vars(inputs), "modes_toml": set_toml_value(inputs.modes_toml, path, value)}
    )


def test_the_default_air_leaves_each_cars_texts_alone():
    for car, files in CARS.items():
        inputs = SimInputs.read(car)
        assert inputs == SimInputs.read(car, "constant")
        assert inputs.air == "constant"
        assert inputs.modes_toml == files.modes.read_text()


def test_the_pressure_model_adds_its_table_to_the_reported_cars_modes():
    inputs = SimInputs.read("reported", "pressure")

    assert inputs.air == "pressure"
    assert (
        tomllib.loads(inputs.modes_toml)["pressure_air"]
        == tomllib.loads(CONFIG_PATH.read_text())["pressure_air"]
    )


@pytest.mark.parametrize(
    ("car", "air", "message"),
    [
        ("current", "pressure", "not set up for car 'current'"),
        ("reported", "steam", "air must be one of"),
    ],
)
def test_an_air_model_that_cannot_be_flown_is_refused(car, air, message):
    with pytest.raises(ValueError, match=message):
        SimInputs.read(car, air)


def test_rapier_refuses_the_pressure_model():
    config = load_sim_config(inputs=SimInputs.read("reported", "pressure"))

    with pytest.raises(ValueError, match="only on MuJoCo"):
        run_eval("off", config, 1, 0, None)
    with pytest.raises(ValueError, match="only on MuJoCo"):
        BatchedSim(1, config, 0)
    with pytest.raises(ValueError, match="mujoco"):
        eval.evaluate("pd", "A", "realistic", 1, 0, car="reported", air="pressure")


def test_choosing_the_model_changes_the_physics_hash():
    constant = SimInputs.read("reported")

    assert physics_hash(SimInputs.read("reported", "pressure")) != physics_hash(constant)


def test_changing_any_number_of_the_model_changes_the_physics_hash():
    inputs = SimInputs.read("reported", "pressure")
    table = tomllib.loads(CONFIG_PATH.read_text())["pressure_air"]
    before = physics_hash(inputs)

    for name, value in table.items():
        if name != "curve":
            changed = [value[0] + 0.1, *value[1:]] if name == "tank_centre_m" else value * 1.01
            assert physics_hash(with_modes_value(inputs, f"pressure_air.{name}", changed)) != before
    # The curve runs over many lines: change one number of one row.
    row = "[4.708, 76074.0, 75.00]"
    assert row in inputs.modes_toml
    edited = inputs.modes_toml.replace(row, "[4.708, 76074.0, 75.01]")
    assert physics_hash(SimInputs(**{**vars(inputs), "modes_toml": edited})) != before


def test_every_number_has_a_source_or_says_our_estimate():
    comments: list[str] = []
    after_a_key = False
    keys = []
    for line in CONFIG_PATH.read_text().split("[pressure_air]")[1].splitlines():
        if line.startswith("#"):
            comments = [line] if after_a_key else [*comments, line]
            after_a_key = False
        elif not line:
            comments, after_a_key = [], False
        elif match := re.match(r"(\w+) =", line):
            keys.append(match[1])
            note = " ".join(comments)
            assert "Source:" in note or "our estimate" in note, match[1]
            after_a_key = True

    assert keys == list(tomllib.loads(CONFIG_PATH.read_text())["pressure_air"])


def test_a_baseline_of_the_other_air_model_is_refused(tmp_path):
    path = tmp_path / "baseline.json"
    header = {"simulator": "mujoco", "car": "reported"}
    path.write_text(json.dumps({**header, "episodes": []}))

    with pytest.raises(ValueError, match="another air"):
        read_baseline(path, {**header, "air": "pressure"}, range(0))


def test_a_file_from_before_the_air_choice_is_of_the_constant_model():
    assert EARLIER_DEFAULTS["air"] == "constant"


def test_the_run_tables_refuse_a_report_of_another_air_model(tmp_path):
    path = tmp_path / "report.json"
    path.write_text(json.dumps({"simulator": "mujoco", "air": "pressure"}))

    with pytest.raises(ValueError, match="air model"):
        run_tables.read_report(path)


def test_a_fingerprint_of_the_other_air_model_is_not_compared(tmp_path):
    path = tmp_path / "saved.json"
    saved = PhysicsFingerprint("p", "v", (("free_fall", "0"),))
    path.write_text(
        json.dumps({"physics_fingerprint": saved.to_dict(), "car": "reported", "air": "pressure"})
    )

    with pytest.raises(ValueError, match="pass --air"):
        physics_fingerprint.read_saved(path, "reported")


def setup_file(tmp_path, changes):
    path = tmp_path / "setup.yaml"
    path.write_text(yaml.safe_dump({"parts": {}, "set": changes}))
    return path


def test_a_training_setup_chooses_the_model_and_may_change_its_numbers(tmp_path):
    changes = {"car.name": "reported", "air.model": "pressure"}
    chosen = load_setup(setup_file(tmp_path, changes))
    softer = load_setup(
        setup_file(tmp_path, {**changes, "air.pressure_air.regulator_pressure_pa": 3000000.0})
    )

    assert chosen.config.inputs.air == "pressure"
    assert chosen.sources["air.model"] == "setup.yaml"
    table = tomllib.loads(softer.config.inputs.modes_toml)["pressure_air"]
    assert table["regulator_pressure_pa"] == 3000000.0


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"air.model": "pressure"}, "not set up for car 'current'"),
        ({"car.name": "reported", "air.model": "presure"}, "did you mean pressure"),
        (
            {"car.name": "reported", "air.model": "pressure", "air.pressure_air.curve": [[1.0]]},
            "cannot be set",
        ),
        (
            {
                "car.name": "reported",
                "air.model": "pressure",
                "air.pressure_air.regulator_pressure_pa": 100.0,
            },
            "nozzle_exit_pressure_pa",
        ),
    ],
)
def test_a_setup_that_cannot_fly_the_model_is_refused(tmp_path, changes, message):
    with pytest.raises(ValueError, match=message):
        load_setup(setup_file(tmp_path, changes))


def test_pd_flies_the_new_air_and_beats_off():
    pytest.importorskip("ninelives_mujoco")
    reports = {
        controller: eval.evaluate(
            controller, "A", "realistic", 16, 0, simulator="mujoco", car="reported", air="pressure"
        )
        for controller in ("off", "pd")
    }

    assert reports["pd"]["air"] == "pressure"
    assert reports["pd"]["summary"]["success_rate"] > reports["off"]["summary"]["success_rate"]


def test_the_report_of_the_new_air_is_named_and_hashed_apart(tmp_path):
    pytest.importorskip("ninelives_mujoco")
    constant, pressure = (
        eval.evaluate("pd", "A", "realistic", 2, 0, simulator="mujoco", car="reported", air=air)
        for air in ("constant", "pressure")
    )

    assert "air" not in constant
    assert pressure["physics_hash"] != constant["physics_hash"]
    assert pressure["physics_fingerprint"] != constant["physics_fingerprint"]
    assert (
        eval.write_report(pressure, tmp_path).name
        == "eval_pd_A_realistic_reported_pressure_air.json"
    )


def test_a_recording_of_the_new_air_replays_exactly(tmp_path):
    pytest.importorskip("ninelives_mujoco")
    pytest.importorskip("mcap_protobuf")
    from ninelives.replay_recording import read_run, replay

    eval.evaluate(
        "pd",
        "A",
        "realistic",
        1,
        0,
        simulator="mujoco",
        car="reported",
        air="pressure",
        record=RecordRequest((0,), tmp_path),
    )
    recording = tmp_path / "seed_0.mcap"

    metadata = read_run(recording).metadata
    assert metadata["air"] == "pressure"
    assert metadata["physics_hash"] == physics_hash(SimInputs.read("reported", "pressure"))
    assert metadata["physics_hash"] != physics_hash(SimInputs.read("reported"))
    assert replay(recording) is None


@pytest.fixture(scope="module")
def published():
    return json.loads(measure_air_model.OUT_PATH.read_text())


def test_the_published_comparison_is_of_todays_configs(published):
    assert published["car"] == "reported"
    assert published["weights"] == pytest.approx(measure_air_model.weights())
    for air, result in published["pd"]["models"].items():
        assert result["episodes"] == 1000
        assert result["physics_hash"] == physics_hash(SimInputs.read("reported", air)), (
            "stale: run `python -m ninelives.measure_air_model`"
        )


def test_the_published_verdicts_follow_from_the_published_figures(published):
    compared = [(published["pd"], measure_air_model.PD_HIGHER_IS_BETTER)]
    compared += [
        (burn, measure_air_model.BURN_HIGHER_IS_BETTER) for burn in published["burns"].values()
    ]

    for result, higher_is_better in compared:
        assert result["pressure_vs_constant"] == measure_air_model.compare_figures(
            result["models"], higher_is_better
        )


def test_the_published_burns_are_what_the_simulator_flies(published):
    pytest.importorskip("ninelives_mujoco")
    for name in measure_air_model.BURNS:
        again = measure_air_model.measure_burn(name)
        for air, figures in again["models"].items():
            recorded = published["burns"][name]["models"][air]
            for figure in ("half_thrust_s", "end_s", "impulse_n_s", "gas_used_kg"):
                assert figures[figure] == pytest.approx(recorded[figure], rel=1e-3), (name, air)


def test_the_comparison_command_writes_both_models(tmp_path):
    pytest.importorskip("ninelives_mujoco")
    out = tmp_path / "air.json"

    measure_air_model.main(["--episodes", "2", "--out", str(out)])

    written = json.loads(out.read_text())
    assert set(written["burns"]) == {"lift", "rear", "lift_and_rear"}
    assert written["burns"]["lift_and_rear"]["source"].startswith("no source")
    assert set(written["pd"]["models"]) == {"constant", "pressure"}
    assert written["pd"]["models"]["pressure"]["episodes"] == 2

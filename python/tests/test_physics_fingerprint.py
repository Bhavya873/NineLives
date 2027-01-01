"""The physics fingerprint: each flight reaches its part, the hashes repeat, a small change
to any part is named, and the command says what moved. Skipped without the C++ build
(CONTRIBUTING.md). No hash is written down here: Mac and Linux may differ."""

import dataclasses
import json
import re
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("ninelives_mujoco")

from ninelives import fingerprint  # noqa: E402
from ninelives import physics_fingerprint as pf  # noqa: E402
from ninelives.sim_config import REPO_ROOT, SimInputs, load_sim_config  # noqa: E402
from ninelives_sim import MujocoEval, mujoco_row_fields, nozzle_names  # noqa: E402

INPUTS = SimInputs.read()
CONFIG_JSON = load_sim_config(inputs=INPUTS)
CONFIG = json.loads(CONFIG_JSON)
ROW = pf._slices(mujoco_row_fields())


def take(
    config: dict = CONFIG, threads: int = 1, urdf: str = INPUTS.urdf
) -> fingerprint.PhysicsFingerprint:
    return pf.physics_fingerprint(json.dumps(config), urdf, threads)


@pytest.fixture(scope="module")
def before() -> fingerprint.PhysicsFingerprint:
    return take()


def edited(name: str, old: str, new: str, config: dict = CONFIG) -> dict:
    """The config with the first `old` in the file text `name` replaced."""
    assert old in config[name]
    return {**config, name: config[name].replace(old, new, 1)}


def nozzle_force(name: str, force_n: str) -> dict:
    text, count = re.subn(
        rf'(name = "{name}"[^\[]*\[[^\]]*\]\s*direction = \[[^\]]*\]\s*max_force_n = )[\d.]+',
        rf"\g<1>{force_n}",
        CONFIG["vehicle_toml"],
    )
    assert count == 1
    return {**CONFIG, "vehicle_toml": text}


# Flying each flight on its own, so that what it reached can be checked.
@pytest.fixture(scope="module")
def flown() -> dict:
    flights, skipped = pf.flight_plan(CONFIG)
    assert not skipped
    results = {}
    for flight in flights:
        ((_, row, events),) = pf.fly_batch({**CONFIG, "stage": "A"}, INPUTS.urdf, [flight], 1)
        names = [re.match(r'[{"]+(\w+)', text)[1] for _, text in events]
        results[flight.name] = (row, names)
    return results


def field(row: np.ndarray, name: str) -> np.ndarray:
    return row[ROW[name]]


def up_y(row: np.ndarray) -> float:
    x, _, z, _ = field(row, "rotation_xyzw")
    return 1 - 2 * (x * x + z * z)


def airborne(row: np.ndarray) -> bool:
    return not field(row, "wheel_contact").any() and field(row, "position_m")[1] > 1


def used_air(row: np.ndarray) -> bool:
    return field(row, "air_used_kg")[0] > 0


def nozzle_fired(name: str):
    index = nozzle_names().index(name)
    return lambda row, _: field(row, "valve_openings")[index] > 0.9 and used_air(row)


# For each flight, whether it reached the part it is there for.
REACHED = {
    "free_fall": lambda row, _: airborne(row) and not used_air(row),
    "flip": lambda row, _: airborne(row) and up_y(row) < 0,
    **{f"nozzle_{name}": nozzle_fired(name) for name in nozzle_names()},
    "tank_low": lambda row, _: field(row, "air_kg")[0] < 0.5 and used_air(row),
    "ramp_take_off": lambda row, _: airborne(row),
    "wheel_landing": lambda row, events: (
        "AirborneEnd" in events and field(row, "wheel_contact").all()
    ),
    "hard_hit": lambda _, events: "Crash" in events,
    "scrape": lambda _, events: "Scrape" in events and "Crash" not in events,
    "hop": lambda row, _: airborne(row) and used_air(row),
    "boost": lambda row, _: field(row, "position_m")[0] > 0.5 and used_air(row),
    "wind": lambda row, _: np.abs(field(row, "position_m")[[0, 2]]).max() > 0.01,
    "arcade": lambda row, _: used_air(row),
    "changed_car": lambda row, _: used_air(row),
}


def test_every_flight_reaches_its_part(flown):
    assert set(flown) == set(REACHED)
    missed = [name for name, (row, events) in flown.items() if not REACHED[name](row, events)]

    assert not missed


def test_the_fingerprint_repeats_on_one_and_eight_threads(before):
    assert take() == before
    assert take(threads=8) == before


def test_the_fingerprint_repeats_in_a_fresh_process(before):
    script = (
        "from ninelives.physics_fingerprint import car_fingerprint;"
        "print(car_fingerprint('current').hash)"
    )

    done = subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    )

    assert done.stdout.strip() == before.hash


def test_the_stage_mode_and_randomization_of_the_config_change_nothing(before):
    other = load_sim_config("arcade", "D", randomize=True, inputs=INPUTS)

    assert pf.physics_fingerprint(other, INPUTS.urdf, 1) == before


PLANTED = {
    "free_fall": edited("vehicle_toml", "[0.6, 8.0, 5.5]", "[0.6, 8.1, 5.5]"),
    **{
        f"nozzle_{name}": nozzle_force(name, force)
        for name, force in zip(
            nozzle_names(), ["11900.0"] * 4 + ["3950.0"] * 4 + ["7900.0"] * 2, strict=True
        )
    },
    "tank_low": edited("modes_toml", "empty_fade_fraction = 0.02", "empty_fade_fraction = 0.03"),
    "ramp_take_off": edited(
        "vehicle_toml",
        "max_engine_force_per_wheel_n = 7200.0",
        "max_engine_force_per_wheel_n = 7100.0",
    ),
    "wheel_landing": edited(
        "vehicle_toml",
        "suspension_compression_damping_per_kg = 3.5",
        "suspension_compression_damping_per_kg = 3.6",
    ),
    "hard_hit": edited(
        "vehicle_toml", "crash_impact_speed_m_s = 6.0", "crash_impact_speed_m_s = 6.2"
    ),
    "hop": edited("modes_toml", "hop_ff = 0.75", "hop_ff = 0.74"),
    "boost": edited("modes_toml", "boost_ff = 1.0", "boost_ff = 0.98"),
    "wind": edited("scenarios_toml", "mean_speed_m_s = 15.0", "mean_speed_m_s = 15.5"),
    "arcade": edited("modes_toml", "thrust_scale = 2.0", "thrust_scale = 1.95"),
}


@pytest.mark.parametrize("flight", PLANTED)
def test_a_small_change_to_a_part_names_its_flight(before, flight):
    changed = fingerprint.changed_flights(before, take(PLANTED[flight]))

    assert flight in changed


# The plain car's inertia is the URDF's.
def test_a_change_to_the_roll_inertia_names_the_flip(before):
    assert 'ixx="751.561425"' in INPUTS.urdf
    urdf = INPUTS.urdf.replace('ixx="751.561425"', 'ixx="761.561425"')

    assert "flip" in fingerprint.changed_flights(before, take(urdf=urdf))


def test_a_change_to_the_code_for_changed_cars_names_that_flight(before, monkeypatch):
    monkeypatch.setattr(pf, "CHANGED_CAR", {"mass_factor": 1.21})

    assert fingerprint.changed_flights(before, take()) == ["changed_car"]


def test_a_change_to_the_scrape_rules_names_that_flight(before, monkeypatch):
    # The scrape limits are built into the module, so the change is planted in the row the
    # rules read: the normal of a solid's contact is tilted past the scrape angle.
    class Tilted(pf.MujocoCars):
        def __init__(self, *args) -> None:
            super().__init__(*args)
            batch = self.batch

            def step(commands, active, rows) -> None:
                batch.step(commands, active, rows)
                for row in rows:
                    contacts = row[ROW["contacts"]].reshape(-1, 9)
                    contacts[contacts[:, 8] == 1, 5:8] = (0.7, -0.7, 0.0)

            self.batch = SimpleNamespace(step=step, place=batch.place)

    monkeypatch.setattr(pf, "MujocoCars", Tilted)

    assert fingerprint.changed_flights(before, take()) == ["scrape"]


@pytest.mark.parametrize(
    ("config", "part"),
    [
        (nozzle_force("B_L", "0.0"), "nozzle_B_L"),
        (edited("modes_toml", "hop_ff = 0.75", "hop_ff = 0.0"), "hop"),
        (edited("modes_toml", "boost_ff = 1.0", "boost_ff = 0.0"), "boost"),
        (
            edited(
                "scenarios_toml",
                "mean_speed_m_s = 15.0\ngust_std_m_s = 5.0",
                "mean_speed_m_s = 0.0\ngust_std_m_s = 0.0",
            ),
            "wind",
        ),
        (edited("modes_toml", "unlimited_air = false", "unlimited_air = true"), "tank_low"),
        (
            edited("modes_toml", "unlimited_air = true", "unlimited_air = false"),
            "unlimited_air",
        ),
    ],
)
def test_a_part_the_settings_leave_out_is_skipped_and_named(config, part):
    taken = take(config)

    assert part in dict(taken.skipped)
    assert part not in dict(taken.flights)


def test_the_cached_fingerprint_cannot_be_changed_by_a_caller(before):
    pf.cached_physics_fingerprint(CONFIG_JSON, INPUTS.urdf).to_dict()["flights"].clear()

    assert pf.cached_physics_fingerprint(CONFIG_JSON, INPUTS.urdf) == before


def run_command(capsys, *argv: str) -> tuple[int, str]:
    """The command's exit code and what it printed."""
    try:
        pf.main(list(argv))
        code = 0
    except SystemExit as exit_:
        code = exit_.code
    printed = capsys.readouterr()
    return code, printed.out + printed.err


def test_the_command_saves_then_says_same_or_names_the_flight(tmp_path, capsys, monkeypatch):
    saved = tmp_path / "before.json"
    assert run_command(capsys, "--save", str(saved))[0] == 0

    assert run_command(capsys, "--compare", str(saved)) == (0, "same\n")

    planted = dataclasses.replace(INPUTS, vehicle_toml=PLANTED["wheel_landing"]["vehicle_toml"])
    monkeypatch.setattr(pf.SimInputs, "read", classmethod(lambda cls, car, air: planted))
    code, output = run_command(capsys, "--compare", str(saved))

    assert code == 1
    assert output.startswith("changed: ") and "wheel_landing" in output


def test_the_documented_commands_save_and_then_say_same(tmp_path, capsys):
    text = (REPO_ROOT / "CONTRIBUTING.md").read_text()
    commands = re.findall(r"^python -m ninelives\.physics_fingerprint (.+)$", text, re.M)
    saved = str(tmp_path / "before.json")

    save, compare = (command.replace("/tmp/before.json", saved).split() for command in commands)

    assert run_command(capsys, *save)[0] == 0
    assert run_command(capsys, *compare) == (0, "same\n")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (lambda _: "not json", "cannot read"),
        (lambda _: "[]", "not a JSON object"),
        (lambda _: "{}", "no fingerprint"),
        (lambda stored: json.dumps({**stored, "car": "reported"}), "of the car 'reported'"),
        (
            lambda stored: json.dumps(
                {"physics_fingerprint": {**stored["physics_fingerprint"], "platform": "Plan9"}}
            ),
            "never compared across platforms",
        ),
        (
            lambda stored: json.dumps(
                {
                    "physics_fingerprint": {
                        **stored["physics_fingerprint"],
                        "mujoco_version": "0.0",
                    }
                }
            ),
            "different MuJoCo versions",
        ),
        (
            lambda stored: json.dumps(
                {"physics_fingerprint": {**stored["physics_fingerprint"], "hash": "0"}}
            ),
            "does not match the flights",
        ),
    ],
)
def test_the_command_refuses_what_it_cannot_compare(tmp_path, capsys, before, content, message):
    path = tmp_path / "saved.json"
    path.write_text(content({"physics_fingerprint": before.to_dict()}))

    code, output = run_command(capsys, "--compare", str(path))

    assert code == 2
    assert message in output


def test_the_other_car_is_compared_only_with_itself(tmp_path, capsys, before):
    current = tmp_path / "current.json"
    current.write_text(json.dumps({"physics_fingerprint": before.to_dict()}))
    reported = tmp_path / "reported.json"

    code, output = run_command(capsys, "--car", "reported", "--compare", str(current))
    assert code == 2 and "of the car 'current'" in output

    assert run_command(capsys, "--car", "reported", "--save", str(reported))[0] == 0
    stored = json.loads(reported.read_text())["physics_fingerprint"]
    assert set(stored["skipped"]) == {"nozzle_S_RL", "nozzle_S_RR"}
    assert run_command(capsys, "--car", "reported", "--compare", str(reported)) == (0, "same\n")


@pytest.mark.parametrize(
    ("throttles", "buttons", "message"),
    [
        (np.zeros((2, 10), np.float32), [(False, False)], "shape"),
        (np.full((1, 10), 1.1, np.float32), [(False, False)], "from 0 to 1"),
        (np.full((1, 10), np.nan, np.float32), [(False, False)], "from 0 to 1"),
        (np.zeros((1, 10), np.float32), [], "one .hop, boost. pair per car"),
    ],
)
def test_bad_controls_are_refused(throttles, buttons, message):
    rules = MujocoEval("off", CONFIG_JSON, 1, 0)

    with pytest.raises(ValueError, match=message):
        rules.set_controls(throttles, buttons)


def test_starts_are_refused_on_a_course_with_a_driver():
    starts = np.array([[0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]], np.float32)

    with pytest.raises(ValueError, match="no driver"):
        MujocoEval(
            "off", load_sim_config(stage="D"), 1, 0, course_json=pf.RAMP_COURSE, starts=starts
        )

"""The save planner: its config is checked, the physical limit is worked by hand, the labels
follow from what landed a start, and every landing found lands again. The tests that fly
need the C++ build; the last ones check the committed results."""

import dataclasses
import json
import math
import tomllib
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from ninelives import save_planner, save_search, save_study
from ninelives.charts import save_tries_svg
from ninelives.save_config import CONFIG_PATH, Sample, load_planner_config
from ninelives.save_flights import ROW, Flyer, Probe, Tracker, rotate_to_body
from ninelives.save_limit import AirState, CarLimits, car_limits, is_impossible, time_to_ground_s
from ninelives.save_search import Found, Guess, SearchResult, Shape
from ninelives.save_starts import Start, starts_from
from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT
from ninelives.train_config import STAGE_NAMES

POLICY = REPO_ROOT / "models" / "policy.json"

# A made-up car with round numbers: allowed momentum 2000 x 5 = 10,000, the air's angular
# impulse 2 m x 500 m/s = 1,000 per kg, and the thrusters' torque 10,000 per second. Drag
# is left out here and added by the tests of it.
CAR = CarLimits(
    mass_kg=1000.0,
    inertia_kg_m2=(1000.0, 2000.0, 2000.0),
    max_thruster_torque_n_m=10_000.0,
    max_drag_torque_n_m=0.0,
    max_lever_m=2.0,
    exhaust_speed_m_s=500.0,
    unlimited_air=False,
    landing_spin_rad_s=5.0,
    touch_height_m=0.45,
    drag_per_m=1e-9,
)
# Spinning at 20 rad/s in roll: 20,000 N m s, so 10,000 must go. It is 100 m up.
SPINNING = AirState((20.0, 0.0, 0.0), 100.0, 0.0, air_kg=20.0, time_left_s=10.0)


@pytest.mark.parametrize(
    ("change", "impossible"),
    [
        # The air gives 1,000 per kg: 9.9 kg is 100 short of the 10,000, 10.1 kg is not.
        ({"air_kg": 9.9}, True),
        ({"air_kg": 10.1}, False),
        # The torque gives 10,000 per second of the time left.
        ({"time_left_s": 0.99}, True),
        ({"time_left_s": 1.01}, False),
    ],
)
def test_a_start_just_either_side_of_the_limit(change, impossible):
    assert is_impossible(CAR, dataclasses.replace(SPINNING, **change)) is impossible


@pytest.mark.parametrize(
    ("change", "impossible"),
    [
        # In 4 s drag takes 500 x 4 = 2,000, so the air need only give 8,000: 8 kg.
        ({"air_kg": 7.9, "time_left_s": 4.0}, True),
        ({"air_kg": 8.1, "time_left_s": 4.0}, False),
        # While the torque binds, both add: 10,500 per second.
        ({"time_left_s": 0.95}, True),
        ({"time_left_s": 0.96}, False),
    ],
)
def test_drag_takes_spin_out_besides_the_air(change, impossible):
    car = dataclasses.replace(CAR, max_drag_torque_n_m=500.0)

    assert is_impossible(car, dataclasses.replace(SPINNING, **change)) is impossible


def test_drag_alone_can_save_a_car_with_an_empty_tank():
    empty = dataclasses.replace(SPINNING, air_kg=0.0, time_left_s=4.0)

    # 3,000 x 4 = 12,000, more than the 10,000 that must go.
    assert not is_impossible(dataclasses.replace(CAR, max_drag_torque_n_m=3000.0), empty)
    assert is_impossible(CAR, empty)


def test_with_unlimited_air_only_the_time_can_rule_a_start_out():
    car = dataclasses.replace(CAR, unlimited_air=True)

    assert not is_impossible(car, dataclasses.replace(SPINNING, air_kg=0.0))
    assert is_impossible(car, dataclasses.replace(SPINNING, air_kg=0.0, time_left_s=0.99))


def test_the_time_to_the_ground_worked_by_hand():
    # 19.62 m above the touch height with no air: a plain fall of sqrt(2 x 19.62 / 9.81) = 2 s.
    state = AirState((0.0, 0.0, 0.0), 20.07, 0.0, air_kg=0.0, time_left_s=10.0)
    assert time_to_ground_s(CAR, state) == pytest.approx(2.0, rel=1e-4)
    # 19.62 kg of air is 500 x 19.62 / 1000 = 9.81 m/s upwards at once: 1 s up, 4.905 m
    # higher, then sqrt(2 x 24.525 / 9.81) = sqrt(5) s down.
    state = dataclasses.replace(state, air_kg=19.62)
    assert time_to_ground_s(CAR, state) == pytest.approx(1.0 + math.sqrt(5.0), rel=1e-4)
    # Never more than the time left.
    assert time_to_ground_s(CAR, dataclasses.replace(state, time_left_s=1.5)) == 1.5


def test_drag_lengthens_the_fall():
    state = AirState((0.0, 0.0, 0.0), 100.0, 0.0, air_kg=0.0, time_left_s=30.0)

    dragged = time_to_ground_s(dataclasses.replace(CAR, drag_per_m=0.01), state)

    assert dragged > time_to_ground_s(CAR, state)


def test_the_repo_cars_limits_come_from_its_configs():
    vehicle = tomllib.loads((CONFIGS_DIR / "vehicle.toml").read_text())
    modes = tomllib.loads((CONFIGS_DIR / "modes.toml").read_text())

    car = car_limits(vehicle, modes["realistic"])

    # At least the two left lift nozzles: 2 x 12 kN x 0.85 m.
    assert car.max_thruster_torque_n_m > 20_400
    # 0.5 x 1.2 x 8 m2 x 110² m/s, 0.316 m from the centre of mass.
    assert car.max_drag_torque_n_m == pytest.approx(18_367, abs=1)
    # 6 m/s of body impact over the 0.45 m half height.
    assert car.landing_spin_rad_s == pytest.approx(13.333, abs=1e-3)
    assert car_limits(vehicle, modes["arcade"]).unlimited_air


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('method = "cma"', 'method = "magic"', "method"),
        ('guesses = ["pd", "ai", "none"]', 'guesses = ["pd", "pd"]', "guesses"),
        ("tries_per_start = 990", "tries_per_start = 98", "one round"),
        ("population = 33", "population = 1", "population"),
        ('["B_L", "B_R"],', '["B_L", "TOP"],', "nozzle"),
        ("smooth_points = 8", "smooth_points = 11", "6 to 10"),
        ("smooth_points = 8", "smooth_points = 8\nwind = 1", "unknown"),
        ("E = 6.0\n", "", "exactly the stages"),
        ("keep_margin = 0.2", "keep_margin = 0.0", "keep_margin"),
        ('stage = "F"', 'stage = "G"', "study.stage"),
        ("cma_step_s = 0.1", "cma_step_s = 0.008", "cma_step_s"),
        ("F = 4.0", "F = 0.1", "window_s"),
        ('guesses = ["pd", "ai", "none"]', "guesses = 5", "guesses"),
        ('guesses = ["pd", "ai", "none"]', 'guesses = [["pd"]]', "guesses"),
        ('["B_L", "B_R"],', "5,", "nozzle_groups"),
        ('preset = "roll_flip"', "preset = 3", "preset"),
        ("expected = 241", 'expected = "241"', "expected"),
        ("count = 1000", "count = 0", "count"),
    ],
)
def test_a_bad_config_is_refused_by_name(tmp_path, old, new, message):
    text = CONFIG_PATH.read_text()
    assert old in text
    path = tmp_path / "save_planner.toml"
    path.write_text(text.replace(old, new, 1))

    with pytest.raises(ValueError, match=message):
        load_planner_config(path)


@pytest.mark.parametrize(
    ("smooth", "cma", "keeps"),
    [(48, 40, True), (47, 40, False), (54, 45, True), (1, 0, True), (0, 0, False)],
)
def test_the_smooth_search_is_kept_only_for_a_fifth_more_landings(smooth, cma, keeps):
    assert save_study.keeps_smooth(smooth, cma, 0.2) is keeps


def test_the_smooth_curve_passes_through_its_end_points_and_a_step_holds():
    curve = save_search.smooth_basis(101, 6) @ np.arange(6.0)

    assert curve[0] == 0.0
    assert curve[-1] == pytest.approx(5.0)
    assert np.all(np.diff(curve) > 0)
    np.testing.assert_array_equal(
        save_search.step_basis(5, 2) @ np.array([1.0, 2.0, 3.0]), [1, 1, 2, 2, 3]
    )


@pytest.mark.parametrize("method", ["smooth", "cma"])
def test_a_try_is_the_guess_plus_offsets_clamped_to_the_throttle_range(method):
    settings = load_planner_config().search
    shape = Shape.of(method, settings, "F")
    guess = np.full((600, 10), 0.5, np.float32)
    knots = np.stack([np.zeros(shape.knots), np.full(shape.knots, 2.0)])

    tables = shape.tables(guess, 100, knots)

    np.testing.assert_array_equal(tables[0], guess)
    np.testing.assert_array_equal(tables[1, :100], guess[:100])
    assert tables[1].max() == 1.0
    assert np.all(tables[1, 110] == 1.0)


def test_the_window_begins_at_the_flight_but_not_before_the_thrusters_unlock():
    table = np.zeros((600, 10), np.float32)

    assert Guess("pd", table, take_off_step=40).window_start(release_step=36) == 40
    assert Guess("pd", table, take_off_step=0).window_start(release_step=36) == 18


class FakeFlyer:
    """A start whose controllers' tables land again unless `replays` says otherwise."""

    limits = None

    def __init__(self, replays: bool = True) -> None:
        self.replays = replays

    def probe(self, seed):
        return Probe(release_step=0, state=SPINNING)

    def lands_again(self, seed, table):
        return self.replays


def fake_start(landings: dict) -> Start:
    table = np.zeros((600, 10), np.float32)
    guesses = {name: Guess(name, table, 0) for name in ("pd", "ai", "none")}
    return Start(7, None, landings, guesses)


@pytest.mark.parametrize(
    ("landed", "ruled_out", "label"),
    [(True, False, "savable"), (False, True, "impossible"), (False, False, "unknown")],
)
def test_the_label_follows_from_what_landed_the_start(monkeypatch, landed, ruled_out, label):
    searched = []
    monkeypatch.setattr(save_planner, "is_impossible", lambda *_: ruled_out)
    monkeypatch.setattr(
        save_planner,
        "search_start",
        lambda *args: searched.append(args) or SearchResult(None, 990, 0),
    )
    landings = {"ai": np.zeros((600, 10))} if landed else {}

    row = save_planner.label_start(FakeFlyer(), load_planner_config().search, fake_start(landings))

    assert row["label"] == label
    assert bool(searched) is (label == "unknown")


def test_a_landed_start_the_limit_rules_out_is_an_error(monkeypatch):
    monkeypatch.setattr(save_planner, "is_impossible", lambda *_: True)
    start = fake_start({"pd": np.zeros((600, 10))})

    with pytest.raises(RuntimeError, match="physical limit"):
        save_planner.label_start(FakeFlyer(), load_planner_config().search, start)


def test_a_landing_that_does_not_replay_does_not_count(monkeypatch):
    monkeypatch.setattr(save_planner, "is_impossible", lambda *_: False)
    monkeypatch.setattr(save_planner, "search_start", lambda *_: SearchResult(None, 990, 0))
    start = fake_start({"pd": np.zeros((600, 10))})

    row = save_planner.label_start(FakeFlyer(replays=False), load_planner_config().search, start)

    assert row["label"] == "unknown"
    assert row["controllers"] == []
    assert row["replay_failures"] == 1


@pytest.mark.parametrize(
    ("error", "code", "usage"),
    [(ValueError("bad input"), 2, True), (RuntimeError("did not replay"), 1, False)],
)
def test_only_bad_input_is_reported_as_a_usage_error(monkeypatch, capsys, error, code, usage):
    def fail(*_):
        raise error

    monkeypatch.setattr(save_planner, "run_label", fail)

    with pytest.raises(SystemExit) as exit_:
        save_planner.main(["label", "--sample", "roll_flip"])

    message = capsys.readouterr().err + str(exit_.value.code)
    assert str(error) in message
    assert ("usage:" in message) is usage
    assert (exit_.value.code == 2) if code == 2 else isinstance(exit_.value.code, str)


@pytest.mark.parametrize("fails", [False, True])
def test_a_label_run_that_fails_keeps_the_rows_it_had(monkeypatch, tmp_path, fails):
    def label(flyer, search, sample, save):
        save({"starts": [1]})
        if fails:
            raise RuntimeError("late failure")
        return {"starts": [1, 2]}

    monkeypatch.setattr(save_planner, "Flyer", lambda *_: None)
    monkeypatch.setattr(save_planner, "label_sample", label)
    out, partial = tmp_path / "labels.json", tmp_path / "labels.json.partial"

    def run():
        save_planner.main(["label", "--sample", "roll_flip", "--out", str(out)])

    if fails:
        with pytest.raises(SystemExit):
            run()
        assert json.loads(partial.read_text()) == {"starts": [1]}
        assert not out.exists()
    else:
        run()
        assert json.loads(out.read_text()) == {"starts": [1, 2]}
        assert not partial.exists()


@pytest.mark.parametrize(
    "flags",
    [
        ["label"],
        ["label", "--stage", "A", "--mode", "arcade", "--first-seed", "0"],
        ["label", "--sample", "roll_flip", "--stage", "A"],
        ["label", "--sample", "nothing"],
    ],
)
def test_label_needs_a_named_sample_or_every_flag(flags):
    _, args = save_planner.parse_args(flags)

    with pytest.raises(ValueError, match="save planner"):
        save_planner.sample_of(args, load_planner_config())


def test_the_stunt_planner_cannot_take_over_after_a_stage_f_plate():
    """It starts no stunt on a car spinning faster than start_max_spin_rad_s, and the
    weakest plate (times the weakest strength, less the start's own spin) spins it faster."""
    read = lambda name: (CONFIGS_DIR / name).read_text()  # noqa: E731
    stunt = tomllib.loads(read("controllers.toml"))["stunt"]
    widening = tomllib.loads(read("scenarios.toml"))["widening"]["stage_f"]
    inertia = np.array(tomllib.loads(read("vehicle.toml"))["chassis"]["inertia_kg_m2"])
    pieces = json.loads(read("pieces.json"))["pieces"]
    plate = next(piece for piece in pieces if piece["kind"] == "flip_plate")
    presets = [np.array(p["angular_n_m_s"]) for p in plate["presets"] if p["weight"] > 0]
    rolls = [p for p in presets if abs(p[0]) > abs(p[2])]
    flips = [p for p in presets if abs(p[2]) > abs(p[0])]
    mixed = [
        roll * widening["mixed_roll_share"][0] + flip * widening["mixed_pitch_share"][0]
        for roll in rolls
        for flip in flips
    ]

    weakest = min(np.linalg.norm(p / inertia) for p in presets + mixed)

    spin = weakest * widening["strength"][0] - widening["start_spin_rad_s"]
    assert spin > stunt["start_max_spin_rad_s"]


def test_the_chart_draws_a_line_per_search():
    starts = [{"tries": 99, "guess": "pd"}, {"tries": 990, "guess": None}]
    report = {
        "tries_cap": 1000,
        "searches": {method: {"starts": starts} for method in ("smooth", "cma")},
    }

    root = ET.fromstring(save_tries_svg(report))

    assert len(root.findall("{http://www.w3.org/2000/svg}polyline")) == 2


@pytest.fixture(scope="module")
def mujoco():
    pytest.importorskip("ninelives_mujoco")

    def flyer(stage: str) -> Flyer:
        return Flyer(stage, "realistic", POLICY.read_text(), threads=2)

    return flyer


@pytest.mark.parametrize(
    ("shape", "value", "message"),
    [
        ((1, 5, 10), 0.0, "shape"),
        ((2, 5, 9), 0.0, "shape"),
        ((2, 5, 10), 1.5, "0 to 1"),
        ((2, 5, 10), -0.1, "0 to 1"),
        ((2, 5, 10), np.nan, "0 to 1"),
    ],
)
def test_bad_planned_throttles_are_refused(mujoco, shape, value, message):
    from ninelives_sim import MujocoEval

    seeds = np.array([1, 1], np.uint64)

    with pytest.raises(ValueError, match=message):
        MujocoEval.from_plans(mujoco("F").config_json, seeds, np.full(shape, value, np.float32))


def test_flying_pds_commands_as_a_plan_gives_pds_own_flight(mujoco):
    flyer = mujoco("F")
    by_pd, tables = flyer.controller("pd", 1_500_000, 4)

    for car in range(4):
        planned = flyer.plans(1_500_000 + car, tables[car : car + 1])

        assert planned.episodes == by_pd.episodes[car : car + 1]


def test_a_search_finds_a_landing_that_lands_again_and_is_rebuilt_from_its_row(mujoco):
    flyer = mujoco("F")
    settings = load_planner_config().search
    start = next(s for s in starts_from(flyer, 1_500_000, 40) if "pd" in s.landings)
    release = flyer.probe(start.seed).release_step

    result = save_search.search_start(
        flyer, settings, settings.method, start.seed, [start.guesses["pd"]], release, 33
    )

    assert result.found is not None and result.replay_failures == 0
    found = {
        "guess": result.found.guess,
        "window_start": result.found.window_start,
        "knots": result.found.knots.tolist(),
    }
    table = save_planner.found_table(flyer, settings, start.seed, found)
    assert flyer.lands_again(start.seed, table)


def test_a_table_that_does_not_land_is_not_replayed_as_a_landing(mujoco):
    flyer = mujoco("F")

    assert not flyer.lands_again(28_900_005, np.zeros((600, 10), np.float32))


@pytest.mark.parametrize("stage", STAGE_NAMES)
@pytest.mark.parametrize("method", ["smooth", "cma"])
def test_every_stage_can_be_searched(mujoco, stage, method):
    flyer = mujoco(stage)
    settings = dataclasses.replace(load_planner_config().search, population=2)
    start = next(starts_from(flyer, 11, 1))
    guesses = [start.guesses[name] for name in settings.guesses]
    probe = flyer.probe(start.seed)

    result = save_search.search_start(
        flyer, settings, method, start.seed, guesses, probe.release_step, 6
    )

    assert result.tries == 6 or isinstance(result.found, Found)
    # The limit speaks only where no push can follow the one already given.
    assert probe.state is None or stage in "ABF"


def test_the_air_state_of_a_stage_f_start_is_the_car_after_its_plate(mujoco):
    probe = mujoco("F").probe(28_900_005)

    assert probe.release_step > 0
    assert np.linalg.norm(probe.state.spin_body_rad_s) > 3.0
    assert probe.state.vertical_speed_m_s > 5.0


def test_a_sample_is_labelled_and_its_label_file_replays(mujoco):
    flyer = mujoco("F")
    settings = dataclasses.replace(load_planner_config().search, tries_per_start=99)
    sample = Sample("F", "realistic", 1_500_000, 6)

    saved = []
    labelled = save_planner.label_sample(flyer, settings, sample, save=saved.append)
    report = json.loads(json.dumps(labelled))
    assert [len(so_far["starts"]) for so_far in saved] == [1, 2, 3, 4, 5, 6]
    assert saved[-1]["starts"] == report["starts"]

    assert sum(report["labels"].values()) == 6
    assert report["labels"]["savable"] > 0
    assert save_planner.replay(flyer, report) == report["labels"]["savable"]
    with pytest.raises(ValueError, match="another physics_hash"):
        save_planner.replay(flyer, report | {"physics_hash": "0"})


def test_a_sample_without_the_expected_starts_is_refused(mujoco):
    sample = Sample("F", "realistic", 4_000_000, 8, preset="roll_flip", expected=9)

    with pytest.raises(RuntimeError, match="should hold 9 starts"):
        save_planner.label_sample(mujoco("F"), load_planner_config().search, sample)


def test_a_world_vector_is_turned_into_the_bodys_frame():
    # A quarter turn about up (+Y) points the body's nose (+X) along the world's -Z.
    quarter = np.array([0.0, math.sin(math.pi / 4), 0.0, math.cos(math.pi / 4)])

    body = rotate_to_body(quarter, np.array([0.0, 0.0, -1.0]))

    np.testing.assert_allclose(body, [1.0, 0.0, 0.0], atol=1e-12)


def test_the_tracker_keeps_the_longest_flight_and_how_the_car_came_down():
    rows = np.zeros((1, ROW["contacts"].stop), np.float32)
    rows[0, ROW["rotation_xyzw"]] = (0.0, 0.0, 0.0, 1.0)
    tracker = Tracker(rows)
    active, commands = np.array([True]), np.zeros((1, 18))

    def steps(count: int, wheels: float, fall_m_s: float = 0.0) -> None:
        rows[0, ROW["wheel_contact"]] = wheels
        rows[0, ROW["linear_velocity_before_step_m_s"]] = (0.0, -fall_m_s, 2.0)
        for _ in range(count):
            tracker(commands, active)

    steps(5, wheels=1.0)
    steps(100, wheels=0.0)
    steps(1, wheels=1.0, fall_m_s=4.0)
    steps(50, wheels=1.0)

    assert tracker.longest_flight_start[0] == 5
    assert tracker.longest_wheels_run[0] == 51
    np.testing.assert_allclose(tracker.touch[0], [0.0, 0.0, 4.0, 2.0])


@pytest.mark.parametrize("name", ["roll_flip", "stage_f", "stage_d"])
def test_a_committed_label_file_adds_up(name):
    report = json.loads((save_planner.RESULTS_DIR / f"{name}.json").read_text())
    rows = report["starts"]

    assert sum(report["labels"].values()) == len(rows)
    assert len({row["seed"] for row in rows}) == len(rows)
    for label, count in report["labels"].items():
        assert sum(row["label"] == label for row in rows) == count
    for row in rows:
        landed = bool(row["controllers"]) or row["search"] is not None
        assert landed == (row["label"] == "savable"), row["seed"]
    assert report["search"]["tries_per_start"] == load_planner_config().search.tries_per_start


def test_the_committed_comparison_ran_both_searches_on_the_same_starts():
    report = json.loads((save_planner.RESULTS_DIR / "comparison.json").read_text())
    smooth, cma = report["searches"]["smooth"], report["searches"]["cma"]
    config = load_planner_config()

    assert [s["seed"] for s in smooth["starts"]] == [s["seed"] for s in cma["starts"]]
    assert len(smooth["starts"]) == config.study.compare_starts
    for search in (smooth, cma):
        assert all(s["tries"] <= report["tries_cap"] for s in search["starts"])
        assert search["landed"] == sum(s["guess"] is not None for s in search["starts"])
    kept = save_study.keeps_smooth(smooth["landed"], cma["landed"], report["keep_margin"])
    assert report["keep"] == ("smooth" if kept else "cma") == config.search.method

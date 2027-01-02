"""The save planner: its config is checked, the labels follow from what landed a start, and
every landing found lands again. The physical limit is worked by hand in nl-rules. The
tests that fly need the C++ build; the last ones check the committed results."""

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
from ninelives.save_flights import (
    ROW,
    AirState,
    Flyer,
    Probe,
    Tracker,
    finish_ahead_m,
    rotate_to_body,
)
from ninelives.save_search import Found, Guess, SearchResult, Shape
from ninelives.save_starts import Start, starts_from
from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT, load_sim_config
from ninelives.train_config import STAGE_NAMES
from ninelives_sim import SaveLimit, scenario_verdicts

POLICY = REPO_ROOT / "models" / "policy.json"

# A state the fake flyer probes; the limit itself is tested in nl-rules.
SPINNING = AirState((20.0, 0.0, 0.0), 100.0, 0.0, air_kg=20.0, time_left_s=10.0)


def test_the_limit_of_the_planners_car_rules_out_only_what_cannot_be_saved():
    limit = SaveLimit(load_sim_config("realistic", "F"))
    # 850,000 N m s of roll with a hundredth of a second left and no air.
    hopeless = AirState((1000.0, 0.0, 0.0), 1.0, 0.0, air_kg=0.0, time_left_s=0.01)

    assert limit.rules_out(**dataclasses.asdict(hopeless))
    assert not limit.rules_out(**dataclasses.asdict(SPINNING))
    # A finish half a metre ahead is crossed before the car comes down.
    in_reach = dataclasses.replace(hopeless, finish_ahead_m=0.5)
    assert not limit.rules_out(**dataclasses.asdict(in_reach))


@pytest.mark.parametrize("change", [{"air_kg": -1.0}, {"height_m": math.nan}])
def test_the_limit_refuses_a_state_that_cannot_be(change):
    limit = SaveLimit(load_sim_config("realistic", "F"))

    with pytest.raises(ValueError, match="save limit"):
        limit.rules_out(**dataclasses.asdict(dataclasses.replace(SPINNING, **change)))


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
        ("G = 6.0\n", "", "exactly the stages"),
        ("[0.25, 0.5, 0.75, 1.0]", "[]", "difficulty_bands"),
        ("[0.25, 0.5, 0.75, 1.0]", "[0.5, 0.25]", "difficulty_bands"),
        ("[0.25, 0.5, 0.75, 1.0]", "[0.5, 1.5]", "difficulty_bands"),
        ("[0.25, 0.5, 0.75, 1.0]", "0.5", "difficulty_bands"),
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

    def __init__(self, replays: bool = True, ruled_out: bool = False) -> None:
        self.replays = replays
        self.ruled_out = ruled_out

    def rules_out(self, state):
        return self.ruled_out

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
    monkeypatch.setattr(
        save_planner,
        "search_start",
        lambda *args: searched.append(args) or SearchResult(None, 990, 0),
    )
    landings = {"ai": np.zeros((600, 10))} if landed else {}

    flyer = FakeFlyer(ruled_out=ruled_out)
    row = save_planner.label_start(flyer, load_planner_config().search, fake_start(landings))

    assert row["label"] == label
    assert bool(searched) is (label == "unknown")


def test_a_landed_start_the_limit_rules_out_is_an_error():
    start = fake_start({"pd": np.zeros((600, 10))})

    with pytest.raises(RuntimeError, match="physical limit"):
        save_planner.label_start(FakeFlyer(ruled_out=True), load_planner_config().search, start)


def test_a_landing_that_does_not_replay_does_not_count(monkeypatch):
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


@pytest.mark.parametrize(("yaw_deg", "ahead_m"), [(0.0, 90.0), (90.0, 5.0)])
def test_the_finish_is_measured_along_its_heading(yaw_deg, ahead_m):
    finish = {"type": "finish", "pos": [100.0, 0.0, -10.0], "yaw": yaw_deg}
    scenario = {"course": {"pieces": [finish]}}

    # Heading 90 degrees runs along -Z, so 10 m of -Z from z = -5 is 5 m ahead.
    position = np.array([10.0, 1.0, -5.0])

    assert finish_ahead_m(scenario, position) == pytest.approx(ahead_m)


# The obstacle and verdict of a flip plate the limit holds for.
HELD_PLATE = ("flip_plate", "not_ruled_out")


def stage_g_seed(flyer: Flyer, obstacle: str, verdict: str) -> int:
    """The first validation seed with this obstacle and verdict."""
    seeds = range(20_000_000, 20_000_200)
    verdicts = scenario_verdicts(flyer.config_json, list(seeds))
    return next(
        seed
        for seed, said in zip(seeds, verdicts, strict=True)
        if said == verdict and flyer.scenario(seed)["obstacle"] == obstacle
    )


def test_the_air_state_of_a_stage_g_plate_is_the_car_after_its_push(mujoco):
    flyer = mujoco("G")
    seed = stage_g_seed(flyer, *HELD_PLATE)

    probe = flyer.probe(seed)

    assert probe.release_step > 0
    assert probe.state.vertical_speed_m_s > 2.0
    assert probe.state.finish_ahead_m > 20.0
    left_s = flyer.time_limit_s(seed) - probe.release_step / 120
    assert probe.state.time_left_s == pytest.approx(left_s)
    assert not flyer.rules_out(probe.state)


def test_a_stage_g_start_the_limit_does_not_hold_for_has_no_air_state(mujoco):
    flyer = mujoco("G")

    assert flyer.probe(stage_g_seed(flyer, "ramp", "unknown")).state is None


def test_stage_g_is_searched_within_each_scenarios_time_limit(mujoco):
    flyer = mujoco("G")
    settings = dataclasses.replace(load_planner_config().search, population=2)
    start = next(starts_from(flyer, stage_g_seed(flyer, *HELD_PLATE), 1))
    guesses = [start.guesses[name] for name in settings.guesses]
    release = flyer.probe(start.seed).release_step

    result = save_search.search_start(
        flyer, settings, settings.method, start.seed, guesses, release, 6
    )

    assert all(len(g.table) == flyer.control_steps(start.seed) for g in guesses)
    assert result.tries == 6 or isinstance(result.found, Found)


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

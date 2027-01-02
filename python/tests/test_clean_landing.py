"""Clean landings: each limit just inside and just outside, where the limits come from, and
the counts. The tests that fly cars need the C++ build (CONTRIBUTING.md)."""

import json
import tomllib
from pathlib import Path
from typing import Any

import pytest

from ninelives import clean_landing, measure_clean_landings
from ninelives.clean_landing import (
    NOT_MEASURED,
    broken_limits,
    count_landings,
    count_text,
    is_clean,
    load_limits,
)
from ninelives.measure_clean_landings import (
    EPISODES,
    SETTLE_FIRST_SEED,
    SETTLE_PATH,
    percentile_limit_s,
    settle_limit,
)
from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT
from ninelives_sim import physics_dt_s

LIMITS = load_limits()
# Every measure at rest on its limit.
ON_THE_LIMITS = {
    "success": True,
    "hard_landings": 0,
    "landing_heading_error_deg": LIMITS.heading_error_deg,
    "body_touched": False,
    "touchdown_spin_rad_s": LIMITS.spin_rad_s,
    "settle_time_s": LIMITS.settle_after_landing_s,
    "settle_after_landing_s": LIMITS.settle_after_landing_s,
}


def row(**changed: Any) -> dict[str, Any]:  # noqa: ANN401
    return {**ON_THE_LIMITS, **changed}


def test_a_run_on_every_limit_is_clean():
    assert broken_limits(row(), LIMITS) == []
    assert is_clean(row(), LIMITS) is True


@pytest.mark.parametrize(
    ("limit", "changed"),
    [
        ("hard_landing", {"hard_landings": 1}),
        ("heading_error", {"landing_heading_error_deg": LIMITS.heading_error_deg + 0.001}),
        ("body_touch", {"body_touched": True}),
        ("spin", {"touchdown_spin_rad_s": LIMITS.spin_rad_s + 0.001}),
        ("settle_time", {"settle_after_landing_s": LIMITS.settle_after_landing_s + physics_dt_s()}),
        ("settle_time", {"settle_time_s": None, "settle_after_landing_s": None}),
    ],
)
def test_one_measure_past_its_limit_is_not_clean(limit: str, changed: dict[str, Any]):
    assert broken_limits(row(**changed), LIMITS) == [limit]
    assert is_clean(row(**changed), LIMITS) is False


@pytest.mark.parametrize("name", ["landing_heading_error_deg", "touchdown_spin_rad_s"])
def test_a_run_with_no_heading_or_no_flight_passes_that_limit(name: str):
    assert is_clean(row(**{name: None}), LIMITS) is True


def test_a_settle_time_that_is_the_limit_but_for_f32_rounding_passes():
    # Two f32 clock readings that are the limit apart differ from it in the last digits.
    just_over = LIMITS.settle_after_landing_s + 4e-7

    assert is_clean(row(settle_after_landing_s=just_over), LIMITS) is True


def test_the_drive_and_the_jump_before_the_landing_do_not_count_as_settling():
    from_first_contact_s = LIMITS.settle_after_landing_s + 10.0

    assert is_clean(row(settle_time_s=from_first_contact_s), LIMITS) is True


def test_a_run_that_did_not_land_is_never_clean():
    assert broken_limits(row(success=False), LIMITS) == []
    assert is_clean(row(success=False), LIMITS) is False


@pytest.mark.parametrize("name", clean_landing.MEASURES)
def test_a_run_without_a_measure_is_not_measured(name: str):
    without = row()
    del without[name]

    assert broken_limits(without, LIMITS) is None
    assert is_clean(without, LIMITS) is None


@pytest.mark.parametrize("name", ["body_touched", "settle_after_landing_s"])
def test_a_table_null_for_a_newer_measure_is_not_measured(name: str):
    assert is_clean(row(**{name: None}), LIMITS) is None


def test_counts_are_shares_of_all_runs_and_rejections_overlap():
    rows = [
        row(),
        row(hard_landings=2, body_touched=True),
        row(body_touched=True),
        row(success=False, hard_landings=1),
    ]

    counts = count_landings(rows, LIMITS)

    assert counts["runs"] == 4
    assert counts["landings"]["count"] == 3
    assert counts["clean_landings"]["count"] == 1
    # The run that did not land is not among the rejected landings.
    assert counts["rejected_landings"] == {
        "hard_landing": 1,
        "heading_error": 0,
        "body_touch": 2,
        "spin": 0,
        "settle_time": 0,
    }
    # Wilson 95% for 1 of 4, by hand: 4.56% to 69.94%.
    assert counts["clean_landings"]["interval_95"] == pytest.approx([0.04559, 0.69936], abs=1e-4)
    assert count_text(counts) == (
        "landings 3/4 (75.0%, 95% interval 30.1% to 95.4%), "
        "clean landings 1/4 (25.0%, 95% interval 4.6% to 69.9%)"
    )


def test_one_run_without_a_measure_leaves_the_batch_not_measured():
    old = row()
    del old["body_touched"]

    counts = count_landings([row(), old], LIMITS)

    assert counts["landings"]["count"] == 2
    assert counts["clean_landings"] == counts["rejected_landings"] == NOT_MEASURED
    assert count_text(counts).endswith("clean landings not measured")


def test_no_runs_have_no_interval():
    counts = count_landings([], LIMITS)

    assert counts["clean_landings"] == {"count": 0, "interval_95": None}
    assert count_text(counts) == "landings 0/0, clean landings 0/0"


def test_an_old_report_reads_not_measured():
    old = json.loads((REPO_ROOT / "results" / "eval_pd_A_realistic.json").read_text())

    assert count_landings(old["episodes"], LIMITS)["clean_landings"] == NOT_MEASURED
    assert all(is_clean(episode, LIMITS) is None for episode in old["episodes"])


def test_a_report_without_the_settle_time_from_the_landing_reads_not_measured():
    episodes = [ON_THE_LIMITS, row(settle_time_s=None, settle_after_landing_s=None)]
    old = [
        {name: value for name, value in episode.items() if name != "settle_after_landing_s"}
        for episode in episodes
    ]

    counts = count_landings(old, LIMITS)

    assert counts["clean_landings"] == counts["rejected_landings"] == NOT_MEASURED
    assert [is_clean(episode, LIMITS) for episode in old] == [None, None]


def config(name: str) -> dict[str, Any]:
    return tomllib.loads((CONFIGS_DIR / name).read_text())


def test_the_borrowed_limits_are_the_numbers_of_the_keys_named():
    events = config("vehicle.toml")["events"]

    assert LIMITS.hard_landing_compression == events["hard_landing_compression"]
    assert LIMITS.spin_rad_s == events["save_max_spin_rad_s"]
    episode = config("scenarios.toml")["episode"]
    assert LIMITS.heading_error_deg == episode["max_landing_heading_error_deg"]


def test_the_reported_car_has_the_same_borrowed_limits():
    events = config("vehicle_reported.toml")["events"]

    assert events["hard_landing_compression"] == LIMITS.hard_landing_compression
    assert events["save_max_spin_rad_s"] == LIMITS.spin_rad_s


def test_only_a_proposed_limit_may_hold_a_number():
    for name, table in config("clean_landing.toml").items():
        if "source" not in table:
            assert table["proposed"], name
        assert {"source", "proposed", "max_s"} >= set(table), name


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("[hard_landings]\n", "lacks"),
        ("hard_landings = 0\nheading_error = 0\nspin = 0\nsettle_time = 0\n", "must be a table"),
        ('key = "events.no_such_key"', "does not exist"),
        ("max_s = -1.0", "at least 0"),
        ("key = 3", "must be text"),
    ],
)
def test_a_broken_config_says_what_is_wrong(tmp_path: Path, text: str, problem: str):
    good = (CONFIGS_DIR / "clean_landing.toml").read_text()
    if text.startswith("key"):
        good = good.replace('key = "events.save_max_spin_rad_s"', text)
    elif text.startswith("max_s"):
        current = f"max_s = {LIMITS.settle_after_landing_s}"
        assert current in good
        good = good.replace(current, text)
    else:
        good = text
    path = tmp_path / "clean_landing.toml"
    path.write_text(good)

    with pytest.raises(ValueError, match=problem):
        load_limits(path)


@pytest.mark.parametrize("stage", ["A", "F"])
def test_the_results_file_scores_the_published_runs_with_these_limits(stage: str):
    result = json.loads((REPO_ROOT / "results" / "clean_landings.json").read_text())
    published = json.loads(
        (REPO_ROOT / "results" / f"pd_vs_hybrid_reported_{stage}.json").read_text()
    )
    [pd] = published["baseline"]["batches"]
    [hybrid] = published["candidates"]["hybrid"]["batches"]

    assert result["limits"] == vars(LIMITS)
    scored = result["stages"][stage]
    assert scored["pd"]["landings"]["count"] == pd["successes"]
    assert scored["hybrid"]["landings"]["count"] == hybrid["successes"]
    assert scored["hybrid"]["policy_hash"] == hybrid["policy_hash"]


def test_the_percentile_is_the_nearest_rank_rounded_up_to_a_tenth():
    # 20 times: rank ceil(0.95 * 20) = 19, the second largest. 205 steps are 1.7083 s.
    times_s = [0.5] * 18 + [205 * physics_dt_s(), 9.0]

    assert percentile_limit_s(times_s) == 1.8


def test_a_percentile_on_a_tenth_is_not_rounded_up():
    # 204 steps are 1.7 s, and the difference of two f32 clock readings only nearly so.
    assert percentile_limit_s([1.7000004]) == 1.7


def test_no_settle_time_gives_no_limit():
    with pytest.raises(ValueError, match="no landing has a settle time"):
        percentile_limit_s([])


def test_the_proposed_settle_limit_is_the_one_its_saved_calculation_gave():
    saved = json.loads(SETTLE_PATH.read_text())

    assert LIMITS.settle_after_landing_s == saved["max_s"]
    assert saved["seeds"] == {"first": SETTLE_FIRST_SEED, "episodes": EPISODES}


def test_the_limit_comes_from_the_settle_times_after_the_landing(monkeypatch):
    flown = row(settle_time_s=9.0, settle_after_landing_s=0.5)
    report = {**dict.fromkeys(measure_clean_landings.SHARED_SETTINGS), "episodes": [flown]}
    monkeypatch.setattr(measure_clean_landings, "fly", lambda *_: report)

    result = settle_limit(LIMITS, SETTLE_FIRST_SEED, 1)

    assert result["max_s"] == 0.5
    assert result["stages"]["F"] == {"landings": 1, "never_settled": 0}


def test_the_settle_calculation_gives_the_same_number_twice():
    pytest.importorskip("ninelives_mujoco")

    first = settle_limit(LIMITS, 28_740_000, 40)

    assert first == settle_limit(LIMITS, 28_740_000, 40)
    assert first["stages"]["A"]["landings"] > 0

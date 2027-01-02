"""The compare command (docs/run-analysis.md): its counts against the committed reports, its
statistics against numbers worked out by hand, and what it refuses. Needs no C++ build."""

import json
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ninelives import compare_policies, run_tables
from ninelives.compare_policies import holm
from ninelives.fingerprint import PhysicsFingerprint
from ninelives.run_schema import arrow_schema
from ninelives.run_storage import RunStorage
from ninelives.run_tables import build_tables
from ninelives.sim_config import REPO_ROOT

SETTINGS = {
    "stage": "F",
    "mode": "realistic",
    "widened": True,
    "randomized": False,
    "randomize_mode": True,
    "car": "reported",
    "car_model_hash": "car",
    "physics_hash": "physics",
    "mujoco_version": "4.2.0",
    "generator_config_hash": "scenarios",
    "physics_fingerprint_platform": "platform",
    "physics_fingerprint": "fingerprint",
    "controller": "ai",
    "controller_config_hash": "config",
    "git_sha": "commit",
}
# The hand-worked cases fly these; the group tests add `OUTSIDE`.
GROUP_SEEDS = range(50)
OUTSIDE = range(50, 100)


def write_batch(
    folder: Path,
    batch_id: str,
    passed: Iterable[int],
    seeds: Iterable[int] = GROUP_SEEDS,
    change: Callable[[dict], None] = lambda run: None,
    **columns: object,
) -> Path:
    """A `runs` table in which the seeds of `passed` succeeded; seeds below 50 are "hard"."""
    passed = set(passed)
    rows = []
    for seed in seeds:
        run = {
            **SETTINGS,
            "policy_hash": batch_id,
            "batch_id": batch_id,
            "seed": seed,
            "success": seed in passed,
            "preset": "hard" if seed in GROUP_SEEDS else "easy",
            "strength": float(seed % 5),
            "spin_axis": "roll" if seed % 2 else "pitch",
            **columns,
        }
        change(run)
        rows.append(run)
    path = folder / f"{batch_id}.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=arrow_schema("runs")), path)
    return path


def arm(
    folder: Path, name: str, wins: tuple[int, ...], outside: tuple[int, ...] = ()
) -> list[Path]:
    """One batch per count: it passes that many seeds of the group and, if `outside` is
    given, that many of the others."""
    batches = []
    for number, count in enumerate(wins):
        passed = [*GROUP_SEEDS[:count], *(OUTSIDE[: outside[number]] if outside else ())]
        seeds = [*GROUP_SEEDS, *(OUTSIDE if outside else ())]
        batches.append(write_batch(folder, f"{name}{number}", passed, seeds))
    return batches


def compare(baseline: list[Path], candidate: list[Path], **options: object) -> dict:
    return compare_policies.compare_policies(baseline, {"new": candidate}, **options)


def judged(baseline: list[Path], candidate: list[Path], **options: object) -> dict:
    return compare(baseline, candidate, **options)["candidates"]["new"]


@dataclass(frozen=True)
class Case:
    """Success counts of 50 seeds and what they come to, worked out by hand. `outside` are
    counts on 50 more seeds that give another verdict if the group is ignored."""

    baseline: tuple[int, ...]
    candidate: tuple[int, ...]
    verdict: str
    gap: float
    interval: tuple[float, float]
    outside_baseline: tuple[int, ...]
    outside_candidate: tuple[int, ...]


CASES = {
    # Per-seed rates .50 .52 .54 against .60 .62 .64: standard error .016330, 4 degrees of
    # freedom, t = 2.7764.
    "3 against 3, better": Case(
        (25, 26, 27), (30, 31, 32), "better", 0.10, (0.0547, 0.1453), (30, 31, 32), (25, 26, 27)
    ),
    "3 against 3, worse": Case(
        (30, 31, 32), (25, 26, 27), "worse", -0.10, (-0.1453, -0.0547), (25, 26, 27), (30, 31, 32)
    ),
    # Standard error .025820, 50/17 degrees of freedom, t = 3.2188.
    "3 against 3, unclear": Case(
        (25, 26, 27), (25, 27, 29), "unclear", 0.02, (-0.0631, 0.1031), (20, 20, 20), (30, 30, 30)
    ),
    # Gaps .10 .12 .14 to the fixed .50: standard error .011547, 2 degrees, t = 4.3027.
    "3 against fixed, better": Case(
        (25,), (30, 31, 32), "better", 0.12, (0.0703, 0.1697), (30,), (25, 24, 23)
    ),
    "3 against fixed, worse": Case(
        (37,), (30, 31, 32), "worse", -0.12, (-0.1697, -0.0703), (20,), (27, 26, 25)
    ),
    # Gaps -.06 .02 .10: standard error .046188.
    "3 against fixed, unclear": Case(
        (30,), (27, 31, 35), "unclear", 0.02, (-0.1787, 0.2187), (20,), (35, 35, 35)
    ),
}


def assert_case(result: dict, case: Case) -> None:
    assert result["verdict"] == case.verdict
    assert result["gap"] == pytest.approx(case.gap)
    assert result["interval_95"] == pytest.approx(case.interval, abs=1e-4)


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_training_seeds_give_the_hand_worked_verdict(tmp_path, case):
    baseline = arm(tmp_path, "old", case.baseline)
    candidate = arm(tmp_path, "new", case.candidate)

    assert_case(judged(baseline, candidate), case)


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_one_group_is_judged_on_its_own_seeds(tmp_path, case):
    baseline = arm(tmp_path, "old", case.baseline, case.outside_baseline)
    candidate = arm(tmp_path, "new", case.candidate, case.outside_candidate)

    report = compare(baseline, candidate, group="preset=hard")

    assert report["runs"] == len(GROUP_SEEDS)
    assert_case(report["candidates"]["new"], case)
    assert judged(baseline, candidate)["verdict"] != case.verdict


def test_a_fixed_controller_may_be_the_candidate(tmp_path):
    result = judged(arm(tmp_path, "old", (30, 31, 32)), arm(tmp_path, "new", (25,)))

    assert result["test"] == "one-sample t on per-seed gaps"
    assert (result["verdict"], result["gap"]) == ("worse", pytest.approx(-0.12))


def test_the_smallest_visible_gap_grows_with_the_number_of_candidates(tmp_path):
    baseline = arm(tmp_path, "old", (25, 26, 27))
    one, two = arm(tmp_path, "one", (30, 31, 32)), arm(tmp_path, "two", (30, 31, 32))

    alone = judged(baseline, one)["smallest_visible_gap"]
    both = compare_policies.compare_policies(baseline, {"one": one, "two": two})

    # (2.7764 + 0.9410) * 0.016330, and with two candidates (3.4954 + 0.9410) * 0.016330.
    assert alone == pytest.approx(0.0607, abs=1e-4)
    assert both["candidates"]["one"]["smallest_visible_gap"] == pytest.approx(0.0724, abs=1e-4)


def test_one_batch_each_uses_the_paired_test(tmp_path):
    result = judged(arm(tmp_path, "old", (25,)), arm(tmp_path, "new", (35,)))

    # 10 seeds only the candidate passed: p = 2 / 1024, interval (10 -+ 1.96 * sqrt(8)) / 50,
    # and (1.9600 + 0.8416) * sqrt(8) / 50 to be seen.
    assert result["test"] == "paired McNemar"
    assert result["scope"] == compare_policies.TWO_BATCHES
    assert (result["verdict"], result["p"]) == ("better", pytest.approx(2 / 1024))
    assert result["interval_95"] == pytest.approx((0.0891, 0.3109), abs=1e-4)
    assert result["smallest_visible_gap"] == pytest.approx(0.1585, abs=1e-4)


def test_two_policies_that_pass_the_same_runs_are_unclear(tmp_path):
    result = judged(arm(tmp_path, "old", (25,)), arm(tmp_path, "new", (25,)))

    assert (result["verdict"], result["reason"]) == ("unclear", compare_policies.NO_DIFFERENCE)
    assert (result["interval_95"], result["smallest_visible_gap"]) == (None, None)


@pytest.mark.parametrize(
    ("baseline", "candidate"), [((25, 25, 25), (30, 30, 30)), ((25,), (30, 30, 30))]
)
def test_seeds_that_all_agree_give_no_spread_to_judge_by(tmp_path, baseline, candidate):
    result = judged(arm(tmp_path, "old", baseline), arm(tmp_path, "new", candidate))

    assert (result["verdict"], result["reason"]) == ("unclear", compare_policies.NO_SPREAD)
    assert result["gap"] == pytest.approx(0.1)
    assert (result["interval_95"], result["p"], result["p_holm"]) == (None, None, None)
    assert result["smallest_visible_gap"] is None


@pytest.mark.parametrize(
    ("p_values", "adjusted"),
    [([0.03, 0.04], [0.06, 0.06]), ([0.01, 0.04], [0.02, 0.04]), ([0.04, 0.01], [0.04, 0.02])],
)
def test_holm_adjusts_two_candidates(p_values, adjusted):
    assert holm(p_values) == pytest.approx(adjusted)


def test_holm_can_turn_a_lone_better_into_unclear(tmp_path):
    # 6 seeds only a candidate passed: p = 2 / 64 = 0.031, and twice that among two.
    baseline = arm(tmp_path, "old", (25,))
    one, two = arm(tmp_path, "one", (31,)), arm(tmp_path, "two", (31,))

    both = compare_policies.compare_policies(baseline, {"one": one, "two": two})

    assert judged(baseline, one)["verdict"] == "better"
    for result in both["candidates"].values():
        assert (result["p"], result["p_holm"]) == pytest.approx((1 / 32, 1 / 16))
        assert result["verdict"] == "unclear"


@pytest.mark.parametrize(
    "columns",
    [{}, {"controller_config_hash": "tuned"}, {"controller": "hybrid", "git_sha": "later"}],
)
def test_arms_may_differ_in_training_and_controller(tmp_path, columns):
    baseline = [write_batch(tmp_path, "old", range(20))]
    candidate = [write_batch(tmp_path, "new", range(30), **columns)]

    report = compare(baseline, candidate)

    assert report["baseline"]["batches"][0]["policy_hash"] == "old"
    assert report["candidates"]["new"]["batches"][0]["policy_hash"] == "new"
    assert report["candidates"]["new"]["fixed"]["count"] == 10


def test_fixed_and_broken_need_every_batch_of_both_arms_to_agree(tmp_path):
    baseline = [
        write_batch(tmp_path, "old0", [2, 3]),
        write_batch(tmp_path, "old1", [2, 3, 4]),
    ]
    candidate = [
        write_batch(tmp_path, "new0", [0, 1, 4]),
        write_batch(tmp_path, "new1", [0, 4]),
    ]

    result = judged(baseline, candidate)

    assert [run["seed"] for run in result["fixed"]["runs"]] == [0]
    assert [run["seed"] for run in result["broken"]["runs"]] == [2, 3]


def measured(**values: object) -> Callable[[dict], None]:
    """Gives seeds 0 to 3 the failures the cause tests need."""

    def change(run: dict) -> None:
        if run["seed"] < 3:
            run.update(mcap_path=f"recordings/old/seed_{run['seed']}.mcap")
        if run["seed"] in (1, 3):
            run.update(values)

    return change


def test_changed_runs_carry_the_failures_causes_and_both_recordings(tmp_path):
    # Seeds 1 and 3 hit at 7 m/s; seed 3 has no recording.
    baseline = [write_batch(tmp_path, "old", [2], change=measured(closing_speed_m_s=7.0))]

    def recorded(run: dict) -> None:
        if run["seed"] == 2:
            run.update(mcap_path="recordings/new/seed_2.mcap", braking_spare_m=-1.0)

    candidate = [write_batch(tmp_path, "new", [0, 1, 3], change=recorded)]

    result = judged(baseline, candidate)

    assert {run["seed"]: run["causes"] for run in result["fixed"]["runs"]} == {
        0: ["unknown"],
        1: ["hard_hit"],
        3: ["not recorded"],
    }
    assert result["fixed"]["causes"] == {"hard_hit": 1, "unknown": 1, "not recorded": 1}
    assert result["fixed"]["runs"][0]["baseline_recordings"] == ["recordings/old/seed_0.mcap"]
    assert result["fixed"]["runs"][0]["candidate_recordings"] == [None]
    assert result["broken"]["runs"] == [
        {
            "seed": 2,
            "causes": ["late_braking"],
            "baseline_recordings": ["recordings/old/seed_2.mcap"],
            "candidate_recordings": ["recordings/new/seed_2.mcap"],
        }
    ]


def committed(name: str) -> dict:
    path = REPO_ROOT / "results" / "mujoco" / f"eval_{name}_F_realistic.json"
    return json.loads(path.read_text())


def test_fixed_and_broken_counts_equal_those_of_the_two_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(run_tables, "landing_fix_mark", lambda sha: False)
    flown = PhysicsFingerprint("Darwin-arm64", "4.2.0", (("flip", "1"),))
    tables = {}
    for name in ("pd", "hybrid"):
        # Made before reports named their scenarios and fingerprint, which a comparison needs.
        report = committed(name) | {
            "scenarios_hash": "scenarios",
            "physics_fingerprint": flown.to_dict(),
        }
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(report))
        storage = RunStorage(tmp_path.resolve() / name, limit_bytes=10**9)
        tables[name] = build_tables(path, None, storage)[0]
    old, new = (committed(name)["episodes"] for name in ("pd", "hybrid"))
    pairs = list(zip(old, new, strict=True))

    for group in (None, "preset=roof_toss"):
        chosen = [(a, b) for a, b in pairs if group is None or a["preset"] == "roof_toss"]
        fixed = [a["seed"] for a, b in chosen if b["success"] and not a["success"]]
        broke = [a["seed"] for a, b in chosen if a["success"] and not b["success"]]

        report = compare([tables["pd"]], [tables["hybrid"]], group=group)
        result = report["candidates"]["new"]

        assert fixed and report["runs"] == len(chosen)
        assert [run["seed"] for run in result["fixed"]["runs"]] == fixed
        assert [run["seed"] for run in result["broken"]["runs"]] == broke
        assert (result["fixed"]["count"], result["broken"]["count"]) == (len(fixed), len(broke))
        assert result["fixed"]["causes"] == {"not recorded": len(fixed)}


@pytest.mark.parametrize("stage", ["A", "F"])
def test_a_published_report_agrees_with_its_own_runs(stage):
    path = REPO_ROOT / "results" / f"pd_vs_hybrid_reported_{stage}.json"
    report = json.loads(path.read_text())
    result = report["candidates"]["hybrid"]
    [before] = report["baseline"]["batches"]
    [after] = result["batches"]
    fixed, broke = result["fixed"], result["broken"]

    assert fixed["count"] - broke["count"] == after["successes"] - before["successes"]
    for side in (fixed, broke):
        runs = side["runs"]
        assert side["count"] == len(runs) == len({run["seed"] for run in runs})
        assert side["causes"] == Counter(cause for run in runs for cause in run["causes"])
        for run in runs:
            links = [*run["baseline_recordings"], *run["candidate_recordings"]]
            assert [Path(link).name for link in links] == [f"seed_{run['seed']}.mcap"] * 2


@pytest.mark.parametrize(
    ("group", "seeds"),
    [("spin_axis=roll", 25), ("strength>=3", 20), ("strength>=0", 50), ("preset=hard", 50)],
)
def test_a_group_is_chosen_by_what_a_seed_draws(tmp_path, group, seeds):
    baseline, candidate = arm(tmp_path, "old", (25,)), arm(tmp_path, "new", (30,))

    assert compare(baseline, candidate, group=group)["runs"] == seeds


@pytest.mark.parametrize(
    ("group", "message"),
    [
        ("preset=nothing", "no run is in the group"),
        ("success=true", "group must be"),
        ("strength>=hard", "group must be"),
        ("strength>=nan", "group must be"),
        ("preset=", "group must be"),
    ],
)
def test_a_group_that_names_no_runs_is_refused(tmp_path, group, message):
    with pytest.raises(ValueError, match=message):
        compare(arm(tmp_path, "old", (25,)), arm(tmp_path, "new", (30,)), group=group)


STAGE_G = {"stage": "G", "obstacles_hash": "obstacles"}
RANDOMIZED = {"randomized": True}


@pytest.mark.parametrize(
    ("shared", "field", "other"),
    [
        ({}, "stage", "A"),
        ({}, "mode", "arcade"),
        ({}, "widened", False),
        ({}, "randomized", True),
        (RANDOMIZED, "randomize_mode", False),
        ({}, "car", "current"),
        ({}, "car_model_hash", "another"),
        ({}, "physics_hash", "another"),
        ({}, "mujoco_version", "4.1.0"),
        ({}, "generator_config_hash", "another"),
        (STAGE_G, "obstacles_hash", "another"),
        ({}, "physics_fingerprint_platform", "another"),
        ({}, "physics_fingerprint", "another"),
    ],
)
def test_batches_flown_differently_are_refused(tmp_path, shared, field, other):
    first = write_batch(tmp_path, "old", range(20), **shared)
    second = write_batch(tmp_path, "new", range(30), **{**shared, field: other})
    ours = {**SETTINGS, **shared}[field]

    message = f"{field} differs: {ours!r} in {first}, {other!r} in {second}"
    with pytest.raises(ValueError, match=re.escape(message)):
        compare([first], [second])


@pytest.mark.parametrize(
    ("shared", "field", "unknown"),
    [
        ({}, "generator_config_hash", None),
        ({}, "physics_fingerprint", "no fingerprint"),
        (STAGE_G, "obstacles_hash", None),
        (RANDOMIZED, "randomize_mode", None),
    ],
)
def test_two_unknown_settings_are_not_taken_to_be_equal(tmp_path, shared, field, unknown):
    columns = {**shared, field: unknown}
    batches = [write_batch(tmp_path, name, range(20), **columns) for name in ("old", "new")]

    with pytest.raises(ValueError, match=f"{field} of .* is unknown"):
        compare(batches[:1], batches[1:])


def test_draw_mode_and_obstacles_do_not_matter_where_they_do_not_apply(tmp_path):
    baseline = write_batch(tmp_path, "old", range(20), randomize_mode=None)
    candidate = write_batch(
        tmp_path, "new", range(30), randomize_mode=False, obstacles_hash="unused"
    )

    assert compare([baseline], [candidate])["runs"] == len(GROUP_SEEDS)


def test_one_recorded_run_gives_an_older_batch_its_scenarios_hash(tmp_path):
    def only_first(value: str) -> Callable[[dict], None]:
        return lambda run: run.update(generator_config_hash=value if run["seed"] == 0 else None)

    baseline = write_batch(tmp_path, "old", range(20), change=only_first("scenarios"))
    same = write_batch(tmp_path, "same", range(30))
    edited = write_batch(tmp_path, "edited", range(30), change=only_first("edited"))

    assert compare([baseline], [same])["settings"]["generator_config_hash"] == "scenarios"
    with pytest.raises(ValueError, match="generator_config_hash differs"):
        compare([baseline], [edited])


def test_a_batch_of_two_scenarios_hashes_is_refused(tmp_path):
    def mixed(run: dict) -> None:
        run.update(generator_config_hash=f"hash{run['seed'] % 2}")

    batch = write_batch(tmp_path, "old", range(20), change=mixed)

    with pytest.raises(ValueError, match="several generator_config_hash: hash0, hash1"):
        compare([batch], arm(tmp_path, "new", (30,)))


def test_other_scoring_seeds_are_refused(tmp_path):
    baseline = write_batch(tmp_path, "old", range(20))
    candidate = write_batch(tmp_path, "new", range(20), seeds=range(1, 51))

    with pytest.raises(ValueError, match=r"seeds differ: .* only one of them has \[0, 50\]"):
        compare([baseline], [candidate])


@pytest.mark.parametrize(
    ("column", "value"), [("preset", "easy"), ("strength", 9.0), ("spin_axis", "mixed")]
)
def test_a_seed_that_drew_another_start_is_refused(tmp_path, column, value):
    baseline = write_batch(tmp_path, "old", range(20))
    candidate = write_batch(
        tmp_path, "new", range(30), change=lambda run: run["seed"] or run.update({column: value})
    )

    with pytest.raises(ValueError, match=f"seed 0: {column} differs"):
        compare([baseline], [candidate])


def test_exam_seeds_are_refused_unless_the_exam_asks(tmp_path):
    seeds = range(29_999_999, 30_000_002)
    baseline = [write_batch(tmp_path, "old", [], seeds=seeds)]
    candidate = [write_batch(tmp_path, "new", seeds, seeds=seeds)]

    with pytest.raises(ValueError, match="seed 30000001 is an exam seed"):
        compare(baseline, candidate)
    assert compare(baseline, candidate, allow_exam_seeds=True)["runs"] == len(seeds)


def test_the_first_exam_seed_is_30000000(tmp_path):
    def flown(seeds: range) -> tuple[list[Path], list[Path]]:
        old, new = (write_batch(tmp_path, name, [], seeds=seeds) for name in ("old", "new"))
        return [old], [new]

    assert compare(*flown(range(29_999_999, 30_000_000)))["runs"] == 1
    with pytest.raises(ValueError, match="exam seed"):
        compare(*flown(range(30_000_000, 30_000_001)))


@pytest.mark.parametrize(
    ("second", "message"),
    [
        ({"controller": "hybrid"}, "controller within candidate new differs"),
        ({"controller_config_hash": "tuned"}, "controller_config_hash within candidate new"),
        ({"policy_hash": "new0"}, "holds policy_hash 'new0' twice"),
    ],
)
def test_an_arm_must_be_one_recipe_with_one_batch_per_seed(tmp_path, second, message):
    candidate = [
        write_batch(tmp_path, "new0", range(20)),
        write_batch(tmp_path, "new1", range(30), **second),
    ]

    with pytest.raises(ValueError, match=message):
        compare(arm(tmp_path, "old", (25,)), candidate)


@pytest.mark.parametrize(
    ("baseline", "candidates", "message"),
    [
        ([], {"new": []}, "the baseline has no batch"),
        (["old"], {"new": []}, "candidate new has no batch"),
        (["old"], {}, "at least one candidate"),
    ],
)
def test_an_empty_comparison_is_refused(tmp_path, baseline, candidates, message):
    batches = [write_batch(tmp_path, name, range(20)) for name in baseline]

    with pytest.raises(ValueError, match=message):
        compare_policies.compare_policies(batches, candidates)


def test_a_file_that_is_not_one_runs_batch_is_refused(tmp_path):
    good = write_batch(tmp_path, "old", range(20))
    text = tmp_path / "text.parquet"
    text.write_text("not parquet")
    table = pq.read_table(good)
    narrow = tmp_path / "narrow.parquet"
    pq.write_table(table.drop_columns(["preset"]), narrow)
    twice = tmp_path / "twice.parquet"
    pq.write_table(pa.concat_tables([table, table]), twice)

    for path, message in (
        (text, "is not a Parquet table"),
        (narrow, "lacks preset"),
        (twice, "each seed once"),
    ):
        with pytest.raises(ValueError, match=message):
            compare([good], [path])


def test_the_command_writes_the_report_and_says_the_verdict(tmp_path, caplog):
    baseline, candidate = arm(tmp_path, "old", (25,)), arm(tmp_path, "new", (35,))
    out = tmp_path / "report.json"
    argv = ["--baseline", str(baseline[0]), "--candidate", "tuned", str(candidate[0])]
    caplog.set_level("INFO")

    compare_policies.main([*argv, "--group", "spin_axis=roll", "--out", str(out)])

    written = json.loads(out.read_text())
    assert written == compare_policies.compare_policies(
        baseline, {"tuned": candidate}, group="spin_axis=roll"
    ) | {"git_sha": written["git_sha"]}
    assert "tuned: " in caplog.text and "5 fixed, 0 broken" in caplog.text


def test_without_an_output_file_the_command_prints_the_report(tmp_path, capsys):
    baseline, candidate = arm(tmp_path, "old", (25,)), arm(tmp_path, "new", (35,))

    compare_policies.main(["--baseline", str(baseline[0]), "--candidate", "new", str(candidate[0])])

    assert json.loads(capsys.readouterr().out)["candidates"]["new"]["fixed"]["count"] == 10


@pytest.mark.parametrize(
    ("candidates", "message"),
    [
        (["--candidate", "{new}"], "takes a name"),
        (["--candidate", "{new}", "{new}"], "takes a name"),
        (["--candidate", "a", "{new}", "--candidate", "a", "{new}"], "two candidates are named"),
        (["--candidate", "a", "{new}", "{new}"], "holds policy_hash"),
        (["--candidate", "a", "{missing}"], "missing.parquet"),
    ],
)
def test_the_command_refuses_bad_arguments(tmp_path, capsys, candidates, message):
    old, new = arm(tmp_path, "old", (25,))[0], arm(tmp_path, "new", (35,))[0]
    names = {"old": old, "new": new, "missing": tmp_path / "missing.parquet"}
    argv = ["--baseline", str(old), *(text.format(**names) for text in candidates)]

    with pytest.raises(SystemExit) as stopped:
        compare_policies.main(argv)

    assert stopped.value.code == 2
    assert message in capsys.readouterr().err

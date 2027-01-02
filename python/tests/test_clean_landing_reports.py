"""Clean landings in eval reports, run tables and the compare command. The test that flies
cars needs the C++ build (CONTRIBUTING.md)."""

import json
import logging
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from test_compare_policies import GROUP_SEEDS, compare, judged, write_batch

from ninelives import compare_policies, eval, run_tables
from ninelives.clean_landing import NOT_MEASURED, count_landings, count_text, load_limits
from ninelives.eval import evaluate, write_report
from ninelives.run_storage import RunStorage
from ninelives.run_tables import build_tables
from ninelives.sim_config import REPO_ROOT

CLEAN = {
    "body_touched": False,
    "hard_landings": 0,
    "settle_time_s": 0.5,
    "settle_after_landing_s": 0.5,
}


def arm_of(folder: Path, name: str, clean: int, rough: int = 0) -> list[Path]:
    """One batch that lands the first `clean + rough` seeds, the last `rough` of them with
    the body touching."""

    def touch(run: dict) -> None:
        run["body_touched"] = clean <= run["seed"] < clean + rough

    seeds = GROUP_SEEDS[: clean + rough]
    return [write_batch(folder, name, seeds, change=touch, **CLEAN)]


def test_eval_tables_and_compare_count_the_same_runs_alike(tmp_path, monkeypatch, caplog):
    pytest.importorskip("ninelives_mujoco")
    monkeypatch.setattr(run_tables, "landing_fix_mark", lambda sha: False)
    report = evaluate("pd", "A", "realistic", 40, 0, simulator="mujoco", car="reported")
    path = write_report(report, tmp_path)
    storage = RunStorage(tmp_path.resolve(), limit_bytes=10**9)
    caplog.set_level(logging.INFO)
    run_tables.main([str(path), "--root", str(storage.root)])
    [runs_path] = (storage.tables / "runs").glob("*.parquet")

    comparison = compare([runs_path], [runs_path])

    scores = report["landing_scores"]
    rows = pq.read_table(runs_path).to_pylist()
    assert sum(row["clean_landing"] for row in rows) == scores["clean_landings"]["count"] > 0
    assert count_landings(rows, load_limits()) == scores
    [batch] = comparison["baseline"]["batches"]
    assert {name: batch[name] for name in scores} == scores
    assert count_text(scores) in caplog.text
    assert count_text(batch) == count_text(scores)
    assert scores["landings"]["count"] > scores["clean_landings"]["count"]


def test_the_eval_command_prints_both_scores(tmp_path, caplog):
    pytest.importorskip("ninelives_mujoco")
    caplog.set_level(logging.INFO)

    eval.main(
        ["--controller", "pd", "--simulator", "mujoco", "--episodes", "2", "--out", str(tmp_path)]
    )

    report = json.loads((tmp_path / "eval_pd_A_realistic.json").read_text())
    assert count_text(report["landing_scores"]) in caplog.text


def test_a_rapier_report_has_no_landing_scores():
    assert "landing_scores" not in evaluate("pd", "A", "realistic", 1, 0)


def test_a_clean_gap_wholly_below_0_is_clearly_lower(tmp_path):
    result = judged(arm_of(tmp_path, "old", 35), arm_of(tmp_path, "new", 25, rough=10))

    # Both land 35 of 50. 10 runs are clean for the baseline alone:
    # (-10 -+ 1.96 * sqrt(10 - 100 / 50)) / 50.
    found = result["clean_landing_gap"]
    assert found["gap"] == pytest.approx(-0.2)
    assert found["interval_95"] == pytest.approx([-0.3109, -0.0891], abs=1e-4)
    assert found["clearly_lower"]
    # The verdict still comes from landings alone, which are the same.
    assert result["verdict"] == "unclear"
    assert compare_policies.clean_gap_text(found) == (
        "clean landing gap -20.0 points (95% interval -31.1 to -8.9), clearly lower"
    )


@pytest.mark.parametrize(
    ("baseline", "candidate"),
    [
        # 2 runs differ: the interval crosses 0.
        ((35, 0), (33, 2)),
        # The candidate is clearly higher.
        ((25, 10), (35, 0)),
        # No run differs, so there is no interval.
        ((35, 0), (35, 0)),
    ],
)
def test_a_gap_that_is_not_wholly_below_0_is_not_clearly_lower(tmp_path, baseline, candidate):
    result = judged(arm_of(tmp_path, "old", *baseline), arm_of(tmp_path, "new", *candidate))

    assert not result["clean_landing_gap"]["clearly_lower"]
    assert "clearly lower" not in compare_policies.clean_gap_text(result["clean_landing_gap"])


# An eval report from before either measure, and one from after `body_touched` only.
@pytest.mark.parametrize("newer", [{}, {"body_touched": False}])
def test_tables_of_a_report_without_a_measure_read_not_measured(tmp_path, monkeypatch, newer):
    monkeypatch.setattr(run_tables, "landing_fix_mark", lambda sha: False)
    old = json.loads(
        (REPO_ROOT / "results" / "mujoco" / "eval_pd_F_realistic.json").read_text()
    ) | {"scenarios_hash": "scenarios"}
    for episode in old["episodes"]:
        episode.update(newer)
    path = tmp_path / "old.json"
    path.write_text(json.dumps(old))
    storage = RunStorage(tmp_path.resolve(), limit_bytes=10**9)

    runs_path, _ = build_tables(path, None, storage)

    rows = pq.read_table(runs_path).to_pylist()
    assert {(row["settle_after_landing_s"], row["clean_landing"]) for row in rows} == {(None, None)}
    assert count_landings(rows, load_limits())["clean_landings"] == NOT_MEASURED


@pytest.mark.parametrize(
    "older",
    [{}, {"body_touched": False, "hard_landings": 0, "settle_time_s": 0.5}],
)
def test_compare_says_not_measured_for_batches_without_a_measure(tmp_path, caplog, older):
    baseline = [write_batch(tmp_path, "old", range(30), **older)]
    candidate = arm_of(tmp_path, "new", 35)
    caplog.set_level(logging.INFO)

    compare_policies.main(
        ["--baseline", str(baseline[0]), "--candidate", "new", str(candidate[0])]
        + ["--out", str(tmp_path / "out.json")]
    )

    comparison = json.loads((tmp_path / "out.json").read_text())
    [before] = comparison["baseline"]["batches"]
    assert before["landings"]["count"] == 30
    assert before["clean_landings"] == NOT_MEASURED
    assert comparison["candidates"]["new"]["clean_landing_gap"] == NOT_MEASURED
    assert "clean landings not measured" in caplog.text
    assert "new: clean landing gap not measured" in caplog.text

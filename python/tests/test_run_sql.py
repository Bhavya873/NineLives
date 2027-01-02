"""The `runs` table and the SQL files in sql/ (docs/run-analysis.md), checked against the
committed Stage F reports they are built from: PD and Hybrid on the same 1,000 seeds, some
of which never landed. Needs no C++ build."""

import hashlib
import json
import statistics
import subprocess
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ninelives import run_tables
from ninelives.fingerprint import PhysicsFingerprint
from ninelives.run_storage import RunStorage
from ninelives.run_tables import build_tables, landing_fix_mark
from ninelives.sim_config import REPO_ROOT

REPORTS = {
    name: REPO_ROOT / "results" / "mujoco" / f"eval_{name}_F_realistic.json"
    for name in ("pd", "hybrid")
}


def episodes(name: str) -> list[dict]:
    return json.loads(REPORTS[name].read_text())["episodes"]


def storage_at(root: Path) -> RunStorage:
    return RunStorage(root.resolve(), limit_bytes=10**9)


def altered(tmp_path: Path, name: str, change) -> Path:
    """A copy of a committed report with `change(report)` applied."""
    report = json.loads(REPORTS[name].read_text())
    change(report)
    path = tmp_path / "altered.json"
    path.write_text(json.dumps(report))
    return path


def ask(storage: RunStorage, query: str, *parameters: str) -> list[dict]:
    """The rows one of the shipped SQL files gives on the tables under `storage`."""
    with duckdb.connect() as connection:
        files = storage.tables / "runs" / "*.parquet"
        connection.execute(
            f"CREATE VIEW runs AS SELECT * FROM read_parquet('{files}', union_by_name=true)"
        )
        cursor = connection.execute((REPO_ROOT / "sql" / query).read_text(), list(parameters))
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


@pytest.fixture
def batches(tmp_path, monkeypatch) -> tuple[RunStorage, dict[str, str]]:
    """Both reports tabled as results from after the landing fix, whatever this checkout's
    history can tell (CI's is shallow)."""
    monkeypatch.setattr(run_tables, "landing_fix_mark", lambda sha: False)
    storage = storage_at(tmp_path)
    ids = {name: build_tables(path, None, storage)[0].stem for name, path in REPORTS.items()}
    return storage, ids


def test_pass_rate_equals_the_results_files(batches):
    storage, ids = batches

    rows = {row["batch_id"]: row for row in ask(storage, "pass_rate.sql")}

    for name, path in REPORTS.items():
        report = json.loads(path.read_text())
        row = rows[ids[name]]
        assert (row["stage"], row["controller"]) == ("F", name)
        assert row["policy_hash"] == report["policy_hash"]
        assert row["runs"] == report["summary"]["episodes"] == len(report["episodes"])
        assert row["passed"] == sum(run["success"] for run in report["episodes"])
        assert row["pass_rate"] == pytest.approx(report["summary"]["success_rate"], abs=1e-6)


def test_broken_and_fixed_runs_are_those_whose_success_differs(batches):
    storage, ids = batches

    rows = ask(storage, "broken_or_fixed.sql", ids["pd"], ids["hybrid"])

    pairs = zip(episodes("pd"), episodes("hybrid"), strict=True)
    expected = {
        old["seed"]: "fixed" if new["success"] else "broken"
        for old, new in pairs
        if old["success"] != new["success"]
    }
    assert {"fixed", "broken"} <= set(expected.values())
    assert {row["seed"]: row["verdict"] for row in rows} == expected


@pytest.mark.parametrize(("column", "value"), [("mode", "arcade"), ("mujoco_version", "0.0.0")])
def test_batches_flown_differently_are_not_compared(batches, tmp_path, column, value):
    storage, ids = batches
    changed = altered(tmp_path, "hybrid", lambda report: report.update({column: value}))
    other = build_tables(changed, None, storage)[0].stem

    rows = ask(storage, "broken_or_fixed.sql", ids["pd"], other)

    assert len(rows) == len(episodes("pd"))
    assert {row["verdict"] for row in rows} == {"not comparable"}


def with_one_recorded_run(storage: RunStorage, batch_id: str, scenarios_hash: str) -> str:
    """A copy of a batch in which only its first run has a recording's scenarios hash."""
    runs = storage.tables / "runs"
    table = pq.read_table(runs / f"{batch_id}.parquet")
    rows = table.to_pylist()
    copy_id = f"{batch_id}-{scenarios_hash}"
    for row in rows:
        row["batch_id"] = copy_id
    rows[0]["generator_config_hash"] = scenarios_hash
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), runs / f"{copy_id}.parquet")
    return copy_id


def test_batches_of_other_scenarios_are_not_compared_even_for_unrecorded_runs(batches):
    storage, ids = batches
    baseline = with_one_recorded_run(storage, ids["pd"], "old")
    same = with_one_recorded_run(storage, ids["hybrid"], "old")
    edited = with_one_recorded_run(storage, ids["hybrid"], "new")

    verdicts = {row["verdict"] for row in ask(storage, "broken_or_fixed.sql", baseline, same)}
    assert verdicts == {"broken", "fixed"}
    rows = ask(storage, "broken_or_fixed.sql", baseline, edited)
    assert len(rows) == len(episodes("pd"))
    assert {row["verdict"] for row in rows} == {"not comparable"}


@pytest.mark.parametrize("query", ["pass_rate.sql", "landing_speed_by_result.sql"])
def test_batches_of_two_cars_are_told_apart(batches, tmp_path, query):
    storage, ids = batches
    reported = altered(tmp_path, "pd", lambda report: report.update(car="reported"))
    other = build_tables(reported, None, storage)[0].stem

    cars = {row["batch_id"]: row["car"] for row in ask(storage, query)}

    assert (cars[ids["pd"]], cars[other]) == ("current", "reported")


def test_landing_speed_skips_runs_that_never_landed(batches):
    storage, ids = batches
    never_landed = [run["seed"] for run in episodes("pd") if run["touchdown_fall_m_s"] is None]

    rows = ask(storage, "landing_speed_by_result.sql")

    assert never_landed
    table = pq.read_table(storage.tables / "runs" / f"{ids['pd']}.parquet")
    speeds = dict(zip(*(table[c].to_pylist() for c in ("seed", "touchdown_fall_m_s")), strict=True))
    assert [speeds[seed] for seed in never_landed] == [None] * len(never_landed)
    for name, batch_id in ids.items():
        expected: dict[tuple, list[float]] = {}
        for run in episodes(name):
            if run["touchdown_fall_m_s"] is not None:
                key = (run["success"], run["crash_cause"])
                expected.setdefault(key, []).append(run["touchdown_fall_m_s"])
        found = {
            (row["success"], row["crash_cause"]): row for row in rows if row["batch_id"] == batch_id
        }
        assert set(found) == set(expected)
        for key, values in expected.items():
            assert found[key]["landings"] == len(values)
            assert found[key]["mean_landing_m_s"] == pytest.approx(statistics.fmean(values))
            assert found[key]["max_landing_m_s"] == max(values)


@pytest.mark.parametrize("mark", [True, None])
def test_landing_speed_leaves_out_old_and_undated_results(tmp_path, monkeypatch, mark):
    monkeypatch.setattr(run_tables, "landing_fix_mark", lambda sha: mark)
    storage = storage_at(tmp_path)
    build_tables(REPORTS["pd"], None, storage)

    assert ask(storage, "landing_speed_by_result.sql") == []


def commit(repo: Path, message: str) -> str:
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "--allow-empty", "--no-gpg-sign", "-qm", message], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return head.stdout.strip()


def test_a_result_is_old_if_its_commit_lacks_the_fix(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    before, fix, after = (commit(tmp_path, name) for name in ("before", "fix", "after"))

    assert landing_fix_mark(before, tmp_path, fix) is True
    assert landing_fix_mark(f"{before}-dirty", tmp_path, fix) is True
    assert landing_fix_mark(fix, tmp_path, fix) is False
    assert landing_fix_mark(after, tmp_path, fix) is False
    for unknown in ("unknown", "0" * 40, "--all"):
        assert landing_fix_mark(unknown, tmp_path, fix) is None


def rows_of(paths: tuple[Path, Path]) -> list[list[dict]]:
    return [pq.read_table(path).to_pylist() for path in paths]


def test_the_same_batch_gives_the_same_rows_and_is_never_overwritten(tmp_path):
    first = build_tables(REPORTS["pd"], None, storage_at(tmp_path / "one"))
    second = build_tables(REPORTS["pd"], None, storage_at(tmp_path / "two"))
    before = [path.read_bytes() for path in first]

    assert [path.name for path in first] == [path.name for path in second]
    assert rows_of(first) == rows_of(second)
    with pytest.raises(ValueError, match="never overwritten"):
        build_tables(REPORTS["pd"], None, storage_at(tmp_path / "one"))
    assert [path.read_bytes() for path in first] == before


def test_a_build_that_fails_to_publish_leaves_no_table(tmp_path, monkeypatch):
    publish = run_tables.publish

    def fail_on_runs(temporary: Path, target: Path) -> None:
        if target.parent.name == "runs":
            raise OSError("disk full")
        publish(temporary, target)

    monkeypatch.setattr(run_tables, "publish", fail_on_runs)

    with pytest.raises(OSError, match="disk full"):
        build_tables(REPORTS["pd"], None, storage_at(tmp_path))
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == []


def test_publishing_over_a_file_is_refused(tmp_path):
    (tmp_path / "new").write_text("new")
    (tmp_path / "old").write_text("old")

    with pytest.raises(ValueError, match="never overwritten"):
        run_tables.publish(tmp_path / "new", tmp_path / "old")
    assert (tmp_path / "old").read_text() == "old"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda report: report.pop("simulator"), "rapier report"),
        (lambda report: report.pop("car_model_hash"), "lacks car_model_hash"),
        (lambda report: report["episodes"][3].pop("success"), "lacks success"),
        (lambda report: report["episodes"].append(report["episodes"][0]), "each seed once"),
        (lambda report: report["episodes"].clear(), "at least one run"),
        (lambda report: report.pop("episodes"), "not an eval report"),
        (lambda report: report["episodes"][0].update(saves="two"), "does not fit"),
    ],
)
def test_a_report_that_cannot_be_tabled_is_refused(tmp_path, capsys, change, message):
    report = altered(tmp_path, "pd", change)

    with pytest.raises(SystemExit) as exit_info:
        run_tables.main([str(report), "--root", str(tmp_path / "root")])

    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.parquet"))


def test_an_old_report_keeps_its_batch_id_and_reads_no_fingerprint(tmp_path):
    report = json.loads(REPORTS["pd"].read_text())
    assert "physics_fingerprint" not in report

    runs_path, _ = build_tables(REPORTS["pd"], None, storage_at(tmp_path))

    content = json.dumps([{**report, "car": "current"}, []], sort_keys=True)
    assert runs_path.stem == hashlib.sha256(content.encode()).hexdigest()[:16]
    table = pq.read_table(runs_path)
    assert set(table["physics_fingerprint"].to_pylist()) == {"no fingerprint"}
    assert set(table["physics_fingerprint_platform"].to_pylist()) == {"no fingerprint"}


def test_the_settings_a_comparison_needs_are_tabled_for_every_run(tmp_path):
    named = {"scenarios_hash": "drawn", "randomize_mode": False, "obstacles_hash": "obstacles"}
    report = altered(tmp_path, "pd", lambda report: report.update(named))

    rows = pq.read_table(build_tables(report, None, storage_at(tmp_path))[0]).to_pylist()

    columns = ("generator_config_hash", "randomize_mode", "obstacles_hash")
    assert {tuple(row[name] for name in columns) for row in rows} == {("drawn", False, "obstacles")}


def test_one_view_reads_tables_from_before_and_after_fingerprints(batches):
    storage, ids = batches
    old = storage.tables / "runs" / f"{ids['pd']}.parquet"
    columns = ["physics_fingerprint", "physics_fingerprint_platform"]
    pq.write_table(pq.read_table(old).drop_columns(columns), old)
    flown = PhysicsFingerprint("Darwin-arm64", "4.2.0", (("flip", "1"),))
    newer = altered(
        tmp_path=storage.root,
        name="hybrid",
        change=lambda report: report.update(physics_fingerprint=flown.to_dict()),
    )
    new_id = build_tables(newer, None, storage)[0].stem
    files = storage.tables / "runs" / "*.parquet"

    with duckdb.connect() as connection:
        found = dict(
            connection.execute(
                "SELECT DISTINCT batch_id, coalesce(physics_fingerprint, 'no fingerprint') "
                f"FROM read_parquet('{files}', union_by_name=true)"
            ).fetchall()
        )

    assert (found[ids["pd"]], found[new_id]) == ("no fingerprint", flown.hash)

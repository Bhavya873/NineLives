"""The idea records (docs/ideas.md): what finish refuses, verdicts worked out by hand,
numbers equal to the compare command's and recordings kept. Needs no C++ build."""

import json
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from test_compare_policies import write_batch

from ninelives import compare_policies, ideas
from ninelives.idea_record import (
    IDEAS_DIR,
    Check,
    Plan,
    Record,
    read_record,
    record_path,
    write_record,
)
from ninelives.idea_verdict import judge_broken, judge_gap, pick_runs, recordings_note
from ninelives.run_space import delete, removable
from ninelives.run_storage import RunStorage
from ninelives.sim_config import REPO_ROOT, SimInputs
from ninelives_sim import text_hash

SEEDS = range(50)
NAME = "made-up"


@dataclass(frozen=True)
class Lab:
    """A git checkout for the records and a storage root for the runs."""

    repo: Path
    storage: RunStorage

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", *args], cwd=self.repo, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "step")
        return self.git("rev-parse", "HEAD")

    @property
    def record(self) -> Path:
        return record_path(self.repo, NAME)

    def fly(
        self,
        batch_id: str,
        passed: Iterable[int],
        seeds: Iterable[int] = SEEDS,
        recorded: bool = True,
        **columns: object,
    ) -> Path:
        """A batch flown at the checkout's commit, each run with a recording."""
        tables = self.storage.tables / "runs"
        tables.mkdir(parents=True, exist_ok=True)
        folder = self.storage.recordings / batch_id
        folder.mkdir(parents=True, exist_ok=True)

        def record(run: dict) -> None:
            if not recorded:
                return
            (folder / f"seed_{run['seed']}.mcap").write_bytes(b"run")
            run["mcap_path"] = f"recordings/{batch_id}/seed_{run['seed']}.mcap"

        columns = {"git_sha": self.git("rev-parse", "HEAD"), **columns}
        return write_batch(tables, batch_id, passed, seeds, record, **columns)

    def fly_arms(
        self, pd: Iterable[int], a: Sequence[Iterable[int]], b: Sequence[Iterable[int]]
    ) -> dict[str, list[Path]]:
        """PD and two kinds with three training seeds each; each item lists the seeds
        that batch passed."""
        tables = {"pd": [self.fly("pd", pd, controller="pd", policy_hash=None)]}
        for kind, batches in (("a", a), ("b", b)):
            tables[kind] = [
                self.fly(f"{kind}{seed}", passed) for seed, passed in enumerate(batches, start=1)
            ]
        return tables

    def finish(self, tables: dict[str, list[Path]]) -> Record:
        return ideas.finish(NAME, tables, self.storage, self.repo / "mlruns", self.repo)


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    made = Lab(tmp_path / "repo", RunStorage((tmp_path / "store").resolve(), 10**9))
    made.repo.mkdir()
    made.git("init", "-q")
    made.git("config", "user.email", "test@localhost")
    made.git("config", "user.name", "test")
    made.commit()
    return made


def kind_checks(kind: str) -> list[Check]:
    return [
        Check(f"{kind} wins", "gap", kind, "pd", 0),
        Check(f"{kind} keeps PD's landings", "broken", kind, "pd", 10),
    ]


def made_up_plan(**changes: object) -> Plan:
    plan = Plan(
        idea="Two kinds of training both beat PD.",
        prediction="Both land more often.",
        started_utc="2027-01-02T00:00:00+00:00",
        stage="F",
        mode="realistic",
        car="reported",
        randomized=False,
        first_seed=0,
        episodes=50,
        arms={"pd": [], "a": [1, 2, 3], "b": [1, 2, 3]},
        checks=[*kind_checks("a"), *kind_checks("b")],
    )
    return replace(plan, **changes)


def start(lab: Lab, plan: Plan | None = None) -> str:
    ideas.start(NAME, plan or made_up_plan(), lab.repo)
    return lab.commit()


def firsts(*counts: int) -> list[range]:
    return [range(count) for count in counts]


# --- Verdicts worked out by hand, on 50 seeds -------------------------------------------
#
# Each kind's three batches against PD's one are judged by a one-sample t on the per-seed
# gaps, with 2 degrees of freedom (t = 4.3027).


@dataclass(frozen=True)
class Case:
    pd: range
    a: list[range]
    b: list[range]
    # In the order of the plan's checks: a wins, a keeps, b wins, b keeps.
    outcomes: list[str]
    decision: str
    gaps: tuple[float, float]
    intervals: tuple[tuple[float, float], tuple[float, float]]
    # Runs of PD's landings that each training seed lost.
    lost: tuple[list[int], list[int]]


CASES = {
    # PD .50. a's gaps .10 .12 .14 and b's .12 .14 .16: standard error .011547, half width
    # .0497. Both pass every run PD passed.
    "kept": Case(
        range(25),
        firsts(30, 31, 32),
        firsts(31, 32, 33),
        ["passed", "passed", "passed", "passed"],
        "kept",
        (0.12, 0.14),
        ((0.0703, 0.1697), (0.0903, 0.1897)),
        ([0, 0, 0], [0, 0, 0]),
    ),
    # PD .60. a's gaps .12 .14 .16. b's are -.06 .02 .10: standard error .046188, half width
    # .1987. b's worst seed passes 0 to 26 and so loses 3 of PD's 30, exactly the 10% limit.
    "unclear": Case(
        range(30),
        firsts(36, 37, 38),
        firsts(27, 31, 35),
        ["passed", "passed", "unclear", "passed"],
        "unclear",
        (0.14, 0.02),
        ((0.0903, 0.1897), (-0.1787, 0.2187)),
        ([0, 0, 0], [3, 0, 0]),
    ),
    # b wins as a does, but its seeds start at 5, so each loses 5 of PD's 25: 20%.
    "dropped": Case(
        range(25),
        firsts(30, 31, 32),
        [range(5, 35), range(5, 36), range(5, 37)],
        ["passed", "passed", "passed", "failed"],
        "dropped",
        (0.12, 0.12),
        ((0.0703, 0.1697), (0.0703, 0.1697)),
        ([0, 0, 0], [5, 5, 5]),
    ),
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES)
def test_the_rule_gives_the_verdict_worked_out_by_hand(lab, case):
    start(lab)

    result = lab.finish(lab.fly_arms(case.pd, case.a, case.b)).result

    assert [check["outcome"] for check in result["checks"]] == case.outcomes
    assert result["decision"] == case.decision
    a_wins, a_keeps, b_wins, b_keeps = result["checks"]
    for wins, gap, interval in zip((a_wins, b_wins), case.gaps, case.intervals, strict=True):
        assert wins["gap"] == pytest.approx(gap)
        assert wins["interval_95"] == pytest.approx(interval, abs=1e-4)
    for keeps, lost in zip((a_keeps, b_keeps), case.lost, strict=True):
        assert [row["broken"] for row in keeps["seeds"]] == lost
        assert [row["landed"] for row in keeps["seeds"]] == [len(case.pd)] * 3
        assert [row["training_seed"] for row in keeps["seeds"]] == [1, 2, 3]


def test_the_reason_names_every_check_and_the_numbers_behind_it(lab):
    start(lab)
    case = CASES["dropped"]

    reason = lab.finish(lab.fly_arms(case.pd, case.a, case.b)).result["reason"]

    assert "a wins passed: a against pd, gap +12.0 points, 95% interval +7.0 to +17.0" in reason
    assert "b keeps PD's landings failed: b lost 5 of pd's 25 landings (20.0%)" in reason


@pytest.mark.parametrize(
    ("interval", "verdict", "limit", "outcome"),
    [
        ((0.0, 0.1), "better", 0, "passed"),
        # 0.07 - 0.05 is a little over 0.02, and (0.07 - 0.05) - 0.02 a little over 0.
        ((0.07 - 0.05, 0.1), "better", 2, "passed"),
        ((0.01, 0.1), "unclear", 0, "unclear"),
        ((-0.01, 0.1), "better", 0, "unclear"),
        ((-0.01, 0.01), "unclear", -2, "passed"),
        ((-0.05, -0.01), "worse", 0, "failed"),
        ((0.01, 0.03), "better", 5, "failed"),
        (None, "unclear", -100, "unclear"),
    ],
)
def test_a_gap_is_judged_by_its_whole_interval(interval, verdict, limit, outcome):
    assert judge_gap(interval, verdict, limit) == outcome


@pytest.mark.parametrize(
    ("lost", "outcome"),
    [
        ([10.0, 0.0], "passed"),
        ([10.1, 0.0], "failed"),
        ([None], "unclear"),
        ([None, 50.0], "failed"),
    ],
)
def test_lost_landings_are_judged_per_training_seed(lost, outcome):
    assert judge_broken(lost, 10) == outcome


def test_a_baseline_that_landed_nothing_leaves_the_check_unclear(lab):
    plan = made_up_plan(arms={"pd": [], "a": []}, checks=[Check("keeps", "broken", "a", "pd", 10)])
    start(lab, plan)
    tables = {"pd": [lab.fly("pd", [], policy_hash=None)], "a": [lab.fly("a", range(5))]}

    result = lab.finish(tables).result

    assert result["decision"] == "unclear"
    assert "pd landed no run" in result["reason"]


# --- The record holds the compare command's numbers ---------------------------------------


def command_report(
    tmp_path: Path, baseline: list[Path], candidate: list[Path], group: str | None
) -> dict:
    out = tmp_path / "report.json"
    compare_policies.main(
        [
            "--baseline",
            *map(str, baseline),
            "--candidate",
            "new",
            *map(str, candidate),
            *([] if group is None else ["--group", group]),
            "--out",
            str(out),
        ]
    )
    return json.loads(out.read_text())


def test_the_numbers_in_a_record_equal_the_compare_commands(lab, tmp_path):
    checks = [
        Check("a wins", "gap", "a", "pd", 0, group="strength>=2"),
        Check("b wins on two seeds", "gap", "b", "pd", 0, seeds=[1, 3]),
        Check("b keeps", "broken", "b", "pd", 10, group="spin_axis=roll"),
    ]
    start(lab, made_up_plan(checks=checks))
    tables = lab.fly_arms(range(25), firsts(30, 31, 32), [range(3, 35), range(5, 36), range(7, 45)])
    lab.finish(tables)

    a_wins, b_wins, b_keeps = read_record(lab.record).result["checks"]

    b_subset = [tables["b"][0], tables["b"][2]]
    for recorded, candidate, group in (
        (a_wins, tables["a"], "strength>=2"),
        (b_wins, b_subset, None),
    ):
        report = command_report(tmp_path, tables["pd"], candidate, group)
        result = report["candidates"]["new"]
        for name in ("test", "gap", "interval_95", "p", "verdict", "reason", "success_rate"):
            assert recorded[name] == result[name]
        assert recorded["against_success_rate"] == report["baseline"]["success_rate"]
        assert recorded["runs"] == report["runs"]
        assert recorded["fixed"] == result["fixed"]["count"]
        assert recorded["broken"] == result["broken"]["count"]
    for row, table in zip(b_keeps["seeds"], tables["b"], strict=True):
        report = command_report(tmp_path, tables["pd"], [table], "spin_axis=roll")
        assert row["broken"] == report["candidates"]["new"]["broken"]["count"]
        assert row["landed"] == report["baseline"]["batches"][0]["successes"]
        assert b_keeps["runs"] == report["runs"]


def test_a_record_names_its_commits_batches_and_arms(lab):
    started = start(lab)
    tables = lab.fly_arms(range(25), firsts(30, 31, 32), firsts(31, 32, 33))

    result = lab.finish(tables).result

    assert result["start_commit"] == started
    assert result["arms"]["b"]["controller"] == "ai"
    assert result["arms"]["b"]["batches"][2] == {
        "training_seed": 3,
        "batch_id": "b3",
        "git_sha": started,
        "policy_hash": "b3",
        "mlflow_run_id": None,
    }
    assert result["arms"]["pd"]["batches"][0]["training_seed"] is None


# --- Recordings ---------------------------------------------------------------------------


def test_linked_recordings_are_kept_and_the_space_command_does_not_offer_them(lab):
    start(lab)
    tables = lab.fly_arms(range(25), firsts(30, 31, 32), [range(5, 35)] * 3)

    picked = lab.finish(tables).result["recordings"]

    linked = {run[side] for run in picked for side in ("arm_recording", "against_recording")}
    assert 3 <= len(linked) <= 10
    assert {run["change"] for run in picked} == {"fixed", "broken"}
    for name in linked:
        assert (lab.storage.root / name).is_file()
        assert name not in removable(lab.storage)
        assert str(Path(name).parent) not in removable(lab.storage)
        with pytest.raises(ValueError, match="will not delete"):
            delete(lab.storage, [name])


def test_runs_that_changed_without_recordings_are_refused(lab):
    start(lab, made_up_plan(arms={"pd": [], "a": []}, checks=[Check("w", "gap", "a", "pd", 0)]))
    tables = {
        "pd": [lab.fly("pd", range(5), recorded=False, policy_hash=None)],
        "a": [lab.fly("a", range(20))],
    }

    with pytest.raises(ValueError, match="none was recorded on both sides"):
        lab.finish(tables)

    assert read_record(lab.record).result is None


def run_of(seed: int, change: str, cause: str = "hard_hit", recording: str | None = "x") -> dict:
    return {
        "seed": seed,
        "change": change,
        "causes": [cause],
        "arm": "a",
        "arm_recording": None if recording is None else f"a/{seed}",
        "against": "pd",
        "against_recording": f"pd/{seed}",
    }


def picked_seeds(watched: list[dict]) -> list[int]:
    return [run["seed"] for run in pick_runs(watched)]


def test_two_fixed_two_broken_and_one_unexplained_run_are_picked_in_seed_order():
    watched = [
        *(run_of(seed, "fixed") for seed in (1, 2, 3)),
        *(run_of(seed, "broken") for seed in (4, 5, 6)),
        run_of(9, "broken", "unknown"),
    ]

    assert picked_seeds(watched) == [1, 2, 4, 5, 9]


def test_a_missing_kind_is_filled_from_the_others():
    assert picked_seeds([run_of(seed, "fixed") for seed in range(8)]) == [0, 1, 2, 3, 4]


def test_a_run_without_both_recordings_is_skipped():
    watched = [run_of(1, "fixed", recording=None), run_of(2, "fixed")]

    assert picked_seeds(watched) == [2]


def test_a_run_two_checks_changed_is_picked_once():
    assert picked_seeds([run_of(1, "fixed"), run_of(1, "fixed")]) == [1]


@pytest.mark.parametrize(
    ("watched", "note"),
    [
        ([], "No run changed"),
        ([run_of(1, "fixed")], "Only 2 recordings"),
        ([run_of(1, "fixed"), run_of(2, "fixed")], None),
    ],
)
def test_a_record_says_when_there_is_little_to_watch(watched, note):
    said = recordings_note(watched, pick_runs(watched))

    assert said is None if note is None else note in said


# --- What finish refuses ------------------------------------------------------------------


def edit(lab: Lab, **changes: object) -> None:
    record = read_record(lab.record)
    write_record(lab.record, replace(record, plan=replace(record.plan, **changes)))


def refused(lab: Lab, tables: dict[str, list[Path]], message: str) -> None:
    before = lab.record.read_text()
    with pytest.raises(ValueError, match=message):
        lab.finish(tables)
    assert lab.record.read_text() == before


def kept_tables(lab: Lab) -> dict[str, list[Path]]:
    case = CASES["kept"]
    return lab.fly_arms(case.pd, case.a, case.b)


LOOSER = [Check("a wins", "gap", "a", "pd", -50), *made_up_plan().checks[1:]]


@pytest.mark.parametrize("committed", [False, True], ids=["uncommitted", "committed"])
@pytest.mark.parametrize(
    ("changes", "field"),
    [({"checks": LOOSER}, "checks"), ({"first_seed": 100}, "first_seed")],
    ids=["limit", "seed"],
)
def test_a_rule_or_seeds_changed_after_start_are_refused(lab, changes, field, committed):
    start(lab)
    edit(lab, **changes)
    if committed:
        lab.commit()

    refused(lab, kept_tables(lab), f"{field} changed after start")


def test_exam_seeds_are_refused_even_when_committed(lab):
    plan = made_up_plan(first_seed=30_000_000)
    write_record(lab.record, Record(plan))
    lab.commit()

    refused(lab, kept_tables(lab), "is an exam seed")


def test_a_note_may_be_written_after_start_and_stays(lab):
    start(lab)
    write_record(lab.record, replace(read_record(lab.record), note="Watch seed 3.\nIt rolls."))

    finished = lab.finish(kept_tables(lab))

    assert finished.note == read_record(lab.record).note == "Watch seed 3.\nIt rolls."
    assert "note" not in finished.result


def test_a_record_that_was_never_committed_is_refused(lab):
    ideas.start(NAME, made_up_plan(), lab.repo)

    refused(lab, kept_tables(lab), "never committed")


def test_batches_flown_before_the_start_commit_are_refused(lab):
    tables = kept_tables(lab)
    start(lab)

    refused(lab, tables, "does not contain the start commit")


def test_an_idea_is_finished_once(lab):
    start(lab)
    tables = kept_tables(lab)
    lab.finish(tables)

    refused(lab, tables, "already has a result")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda tables: tables.pop("b"), "for each of the arms"),
        (lambda tables: tables["b"].pop(), "takes 3 runs tables"),
        (lambda tables: tables["pd"].append(tables["a"][0]), "takes 1 runs tables"),
        (lambda tables: tables.update(b=tables["a"]), "for both arm a and arm b"),
    ],
    ids=["arm missing", "seed missing", "two for PD", "one batch twice"],
)
def test_wrong_tables_are_refused(lab, change, message):
    start(lab)
    tables = kept_tables(lab)
    change(tables)

    refused(lab, tables, message)


def one_arm(lab: Lab, **changes: object) -> None:
    checks = [Check("wins", "gap", "a", "pd", 0)]
    start(lab, made_up_plan(arms={"pd": [], "a": []}, checks=checks, **changes))


@pytest.mark.parametrize(
    ("columns", "seeds", "message"),
    [
        ({"stage": "A"}, SEEDS, "flown with stage 'A'"),
        ({"car": "current"}, SEEDS, "flown with car 'current'"),
        ({}, range(49), "flew 49 seeds"),
        ({}, range(1, 51), "flew 50 seeds from 1 to 50"),
    ],
)
def test_batches_flown_otherwise_than_planned_are_refused(lab, columns, seeds, message):
    one_arm(lab)
    tables = {
        "pd": [lab.fly("pd", range(5), seeds, policy_hash=None, **columns)],
        "a": [lab.fly("a", range(20), seeds, **columns)],
    }

    refused(lab, tables, message)


def test_stage_g_must_fly_exactly_the_seeds_that_are_possible(lab, monkeypatch):
    monkeypatch.setattr(ideas, "flyable_seeds", lambda config, seeds: list(seeds)[:-1])
    one_arm(lab, stage="G")
    obstacles = text_hash([SimInputs.read("reported").obstacles_toml])
    columns = {"stage": "G", "obstacles_hash": obstacles}

    def flown(name: str, seeds: range) -> dict[str, list[Path]]:
        return {
            "pd": [lab.fly(f"pd-{name}", range(5), seeds, policy_hash=None, **columns)],
            "a": [lab.fly(f"a-{name}", range(20), seeds, **columns)],
        }

    refused(lab, flown("short", range(48)), "flew 48 seeds")
    refused(lab, flown("all", SEEDS), "flew 50 seeds")
    assert lab.finish(flown("possible", range(49))).result["checks"][0]["runs"] == 49


def test_stage_g_batches_of_other_obstacles_are_refused(lab):
    one_arm(lab, stage="G")
    columns = {"stage": "G", "obstacles_hash": "another catalogue"}
    tables = {
        "pd": [lab.fly("pd", range(5), policy_hash=None, **columns)],
        "a": [lab.fly("a", range(20), **columns)],
    }

    refused(lab, tables, "obstacles.toml is not what the batches were flown with")


def test_mlflow_runs_are_linked_and_must_have_the_planned_training_seed(lab):
    pytest.importorskip("mlflow")
    from ninelives.model_registry import MODEL_NAME, create_model
    from ninelives.run_tracking import open_store

    store = lab.repo.parent / "mlruns"
    client, experiment = open_store(store)
    create_model(client)
    run_id = client.create_run(experiment).info.run_id
    client.log_param(run_id, "seed", "7")
    client.create_model_version(
        MODEL_NAME, source=store.as_uri(), run_id=run_id, tags={"policy_hash": "abc"}
    )
    for name, seed in (("wrong-seed", 8), ("right-seed", 7)):
        plan = made_up_plan(
            arms={"pd": [], "a": [seed]}, checks=[Check("wins", "gap", "a", "pd", 0)]
        )
        ideas.start(name, plan, lab.repo)
    lab.commit()
    tables = {
        "pd": [lab.fly("pd", range(5), policy_hash=None)],
        "a": [lab.fly("a", range(20), policy_hash="abc")],
    }

    with pytest.raises(ValueError, match="trained its policy with seed 7"):
        ideas.finish("wrong-seed", tables, lab.storage, store, lab.repo)
    result = ideas.finish("right-seed", tables, lab.storage, store, lab.repo).result

    assert result["arms"]["a"]["batches"][0]["mlflow_run_id"] == run_id
    assert result["arms"]["pd"]["batches"][0]["mlflow_run_id"] is None


# --- Starting and listing -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"idea": " "}, "idea must be"),
        ({"stage": "Z"}, "no stage 'Z'"),
        ({"first_seed": 29_999_990}, "seed 30000039 is an exam seed"),
        ({"episodes": 0}, "episodes must be"),
        ({"arms": {"pd": [], "a": [1, 1], "b": [1]}}, "distinct whole numbers"),
        ({"arms": {**made_up_plan().arms, "c": []}}, "no check uses the arm c"),
        ({"checks": []}, "at least one check"),
        ({"checks": kind_checks("a") * 2}, "two checks share a name"),
        ({"checks": [Check("w", "speed", "a", "pd", 0)]}, "measure must be"),
        ({"checks": [Check("w", "gap", "c", "pd", 0)]}, "no arm 'c'"),
        ({"checks": [Check("w", "gap", "a", "a", 0)]}, "both 'a'"),
        ({"checks": [Check("w", "gap", "a", "pd", float("nan"))]}, "limit must be a number"),
        ({"checks": [Check("w", "broken", "a", "pd", 101)]}, "percentage"),
        ({"checks": [Check("w", "gap", "a", "pd", 0, group="mood=bad")]}, "group must be"),
        ({"checks": [Check("w", "gap", "a", "pd", 0, seeds=[4])]}, "no training seed \\[4\\]"),
        ({"checks": [Check("w", "broken", "a", "b", 10)]}, "one training seed at most"),
    ],
)
def test_a_plan_that_cannot_be_judged_is_not_started(lab, changes, message):
    with pytest.raises(ValueError, match=message):
        ideas.start(NAME, made_up_plan(**changes), lab.repo)

    assert not lab.record.exists()


def test_a_name_is_started_once(lab):
    start(lab)

    with pytest.raises(ValueError, match="started once"):
        ideas.start(NAME, made_up_plan(), lab.repo)


def test_a_name_that_could_leave_the_folder_is_refused(lab):
    with pytest.raises(ValueError, match="an idea's name"):
        ideas.start("../escape", made_up_plan(), lab.repo)


def test_a_damaged_record_is_named(lab):
    lab.record.parent.mkdir(parents=True)
    lab.record.write_text("plan: {}\n")

    with pytest.raises(ValueError, match="made-up.yaml is not an idea record"):
        ideas.listing(lab.repo)


def test_list_shows_the_newest_first_with_the_note_apart(lab):
    ideas.start("older", made_up_plan(started_utc="2027-01-01T09:00:00+00:00"), lab.repo)
    ideas.start("newer", made_up_plan(), lab.repo)
    older = record_path(lab.repo, "older")
    result = {"decision": "dropped", "reason": "It lost."}
    write_record(older, replace(read_record(older), note="Rolls late.", result=result))

    assert ideas.listing(lab.repo) == (
        "2027-01-02  newer: not finished\n"
        "  idea: Two kinds of training both beat PD.\n\n"
        "2027-01-01  older: dropped\n"
        "  idea: Two kinds of training both beat PD.\n"
        "  reason: It lost.\n"
        "  note (a person's, not part of the result): Rolls late."
    )


def test_the_commands_start_finish_and_list(lab, capsys):
    ideas.main(
        [
            "start",
            NAME,
            "--idea",
            "A wins.",
            "--predict",
            "By a little.",
            "--stage",
            "F",
            "--car",
            "reported",
            "--seed",
            "0",
            "--episodes",
            "50",
            "--arm",
            "pd",
            "--arm",
            "a",
            "1",
            "2",
            "--check",
            "name=wins",
            "measure=gap",
            "arm=a",
            "against=pd",
            "limit=0",
            "group=strength>=2",
            "seeds=1,2",
        ],
        lab.repo,
    )
    plan = read_record(lab.record).plan
    assert plan.arms == {"pd": [], "a": [1, 2]}
    assert plan.checks == [Check("wins", "gap", "a", "pd", 0.0, "strength>=2", [1, 2])]
    lab.commit()
    pd = lab.fly("pd", range(25), policy_hash=None)
    a = [lab.fly(f"a{seed}", range(29 + seed)) for seed in (1, 2)]

    ideas.main(
        [
            "finish",
            NAME,
            "--runs",
            "pd",
            str(pd),
            "--runs",
            "a",
            *map(str, a),
            "--root",
            str(lab.storage.root),
        ],
        lab.repo,
    )
    ideas.main(["list"], lab.repo)

    assert read_record(lab.record).result["decision"] in capsys.readouterr().out


@pytest.mark.parametrize(
    ("check", "message"),
    [
        (["name=w", "measure=gap", "arm=pd", "against=a"], "lacks limit"),
        (["name=w", "colour=red"], "not 'colour=red'"),
        (["name=w", "measure=gap", "arm=a", "against=pd", "limit=lots"], "limit must be"),
        (["name=w", "measure=gap", "arm=a", "against=pd", "limit=0", "seeds=x"], "whole numbers"),
    ],
)
def test_a_check_written_wrongly_is_explained(check, message):
    with pytest.raises(ValueError, match=message):
        ideas.parse_check(check)


def test_every_committed_record_can_be_read():
    records = sorted((REPO_ROOT / "docs" / "ideas").glob("*.yaml"))

    assert records, f"no record in {IDEAS_DIR}"
    for path in records:
        read_record(path)

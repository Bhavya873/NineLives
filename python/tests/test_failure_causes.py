"""The failure rules (configs/failure_rules.toml): their margins, the likely causes they
name and the first report, whose committed results file must agree with itself and with
the rules."""

import json
import tomllib

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ninelives.failure_causes import (
    RULES,
    RULES_PATH,
    broken,
    likely_causes,
    load_rules,
    main,
    margins,
)
from ninelives.sim_config import CARS, CONFIGS_DIR, REPO_ROOT
from ninelives_sim import text_hash

LIMITS = load_rules()
RULE_NAMES = [rule.name for rule in RULES]
REPORT_PATH = REPO_ROOT / "results" / "failure_causes.json"


def run(seed: int = 0, success: bool = False, **measured: object) -> dict:
    """A `runs` row that keeps every rule, with what `measured` changes."""
    return {
        "seed": seed,
        "success": success,
        "heading_error_at_landing_deg": 10.0,
        "lowest_air_share_in_flight": 0.5,
        "share_at_limit": [0.1, None, 0.2],
        "braking_spare_m": 1.0,
        "closing_speed_m_s": 2.0,
        "mcap_path": "recordings/x",
        **measured,
    }


def test_the_rules_are_checked_in_the_order_they_were_fixed():
    assert RULE_NAMES == [
        "wrong_heading",
        "out_of_air",
        "thruster_at_limit",
        "late_braking",
        "hard_hit",
    ]


def test_each_margin_is_signed_from_its_limit():
    assert margins(run(), LIMITS) == {
        "wrong_heading": pytest.approx(20.0),
        "out_of_air": pytest.approx(0.48),
        "thruster_at_limit": pytest.approx(0.3),
        "late_braking": pytest.approx(1.0),
        "hard_hit": pytest.approx(4.0),
    }


@pytest.mark.parametrize(
    ("rule", "measured"),
    [
        ("wrong_heading", {"heading_error_at_landing_deg": 30.0}),
        ("out_of_air", {"lowest_air_share_in_flight": 0.01}),
        ("thruster_at_limit", {"share_at_limit": [0.1, None, 0.5]}),
        ("late_braking", {"braking_spare_m": -0.1}),
        ("hard_hit", {"closing_speed_m_s": 7.0}),
    ],
)
def test_a_margin_of_0_or_below_breaks_its_rule_and_no_other(rule, measured):
    assert broken(margins(run(**measured), LIMITS)) == [rule]


def test_what_was_not_measured_has_no_margin_and_breaks_nothing():
    unmeasured = {"seed": 0, "success": False, "share_at_limit": [None, None]}

    assert margins(unmeasured, LIMITS) == dict.fromkeys(RULE_NAMES)
    assert broken(margins(unmeasured, LIMITS)) == []


def test_every_match_is_listed_and_a_run_with_none_is_unknown():
    runs = [
        run(1, closing_speed_m_s=9.0, braking_spare_m=-2.0),
        run(2, heading_error_at_landing_deg=None),
        run(3, success=True, share_at_limit=[0.9]),
    ]

    causes = likely_causes(runs, LIMITS)

    assert [(r["seed"], r["causes"]) for r in causes["failed_runs"]] == [
        (1, ["late_braking", "hard_hit"]),
        (2, ["unknown"]),
    ]
    assert (causes["runs"], causes["failures"], causes["unknown"]) == (3, 2, 1)
    assert causes["unknown_share"] == 0.5
    assert causes["rules"]["thruster_at_limit"] == {
        "matched_failures": 0,
        "matched_successes": 1,
        "not_measured_failures": 0,
    }
    assert causes["rules"]["wrong_heading"]["not_measured_failures"] == 1


def test_with_no_failure_there_is_no_unknown_share():
    assert likely_causes([run(success=True)], LIMITS)["unknown_share"] is None


def test_the_rules_limits_are_still_those_of_the_simulator():
    scenarios = tomllib.loads((CONFIGS_DIR / "scenarios.toml").read_text())
    modes = tomllib.loads(CARS["reported"].modes.read_text())
    events = tomllib.loads(CARS["reported"].vehicle.read_text())["events"]

    assert LIMITS["wrong_heading"] == scenarios["episode"]["max_landing_heading_error_deg"]
    assert LIMITS["out_of_air"] == modes["realistic"]["empty_fade_fraction"]
    assert LIMITS["hard_hit"] == events["crash_impact_speed_m_s"]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("[hard_hit]", "[harder_hit]", "the file lacks"),
        ("min_share = 0.02", "least = 0.02", r"\[out_of_air\] lacks"),
        ("max_share = 0.5", 'max_share = "half"', "max_share must be a number"),
        ("max_error_deg = 30.0", "max_error_deg = nan", "max_error_deg must be a number"),
    ],
)
def test_a_broken_rules_file_is_named(tmp_path, old, new, message):
    text = RULES_PATH.read_text()
    assert old in text
    path = tmp_path / "rules.toml"
    path.write_text(text.replace(old, new))

    with pytest.raises(ValueError, match=message):
        load_rules(path)


def test_the_command_prints_a_batchs_causes(tmp_path, capsys):
    path = tmp_path / "runs.parquet"
    pq.write_table(pa.Table.from_pylist([run(5, closing_speed_m_s=9.0)]), path)

    main([str(path)])

    (failed,) = json.loads(capsys.readouterr().out)["failed_runs"]
    assert (failed["seed"], failed["causes"]) == (5, ["hard_hit"])


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (None, "is not a Parquet table"),
        ([{"seed": 1}], "is not a `runs` table"),
        ([run(mcap_path=None)], "no recorded runs"),
    ],
)
def test_the_command_refuses_what_it_cannot_judge(tmp_path, capsys, rows, message):
    path = tmp_path / "runs.parquet"
    if rows is None:
        path.write_text("not parquet")
    else:
        pq.write_table(pa.Table.from_pylist(rows), path)

    with pytest.raises(SystemExit):
        main([str(path)])

    assert message in capsys.readouterr().err


def test_the_first_report_counts_the_failures_of_its_evals(tmp_path):
    pytest.importorskip("ninelives_mujoco")
    from ninelives.eval import evaluate
    from ninelives.measure_failure_causes import measure

    result = measure(first_seed=0, episodes=40)

    assert [(batch["controller"], batch["stage"]) for batch in result["batches"]] == [
        ("pd", "A"),
        ("pd", "F"),
        ("hybrid", "A"),
        ("hybrid", "F"),
    ]
    for batch in result["batches"]:
        report = evaluate(
            batch["controller"],
            batch["stage"],
            "realistic",
            40,
            0,
            simulator="mujoco",
            car="reported",
        )
        failed = [row["seed"] for row in report["episodes"] if not row["success"]]
        assert [failure["seed"] for failure in batch["failed_runs"]] == failed
        assert batch["situations"] == report["summary"]["situations"]
    for checks in result["margin_agreement"].values():
        assert {name: check["mismatched"] for name, check in checks.items()} == {
            name: [] for name in RULE_NAMES
        }
    # Stage F's saves give the heading rule a verdict of the simulator's own.
    assert result["margin_agreement"]["pd_F"]["wrong_heading"]["agree"] > 0


def test_the_published_report_agrees_with_itself_and_with_the_rules():
    result = json.loads(REPORT_PATH.read_text())

    assert result["rules"] == LIMITS
    assert result["rules_hash"] == text_hash([RULES_PATH.read_text()])
    assert not result["git_sha"].endswith("-dirty")
    assert len(result["batches"]) == 4
    for batch in result["batches"]:
        assert batch["runs"] == result["episodes"] == 1000
        assert batch["failures"] == len(batch["failed_runs"])
        assert batch["failures"] == batch["runs"] - round(batch["success_rate"] * batch["runs"])
        unknown = sum(failure["causes"] == ["unknown"] for failure in batch["failed_runs"])
        assert batch["unknown"] == unknown
        assert batch["unknown_share"] == pytest.approx(unknown / batch["failures"])
        for name, counts in batch["rules"].items():
            listed = sum(name in failure["causes"] for failure in batch["failed_runs"])
            assert counts["matched_failures"] == listed
    for checks in result["margin_agreement"].values():
        for check in checks.values():
            compared = check["agree"] + len(check["mismatched"])
            assert compared + sum(check["not_compared"].values()) == result["episodes"]
            assert check["mismatched"] == []

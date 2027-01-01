"""The flight check: its pass rule and baseline on made-up runs, then on the real car with
weaker nozzles (needs ninelives_mujoco)."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ninelives import flight_check
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import load_sim_config

EPISODES = flight_check.SETTINGS["episodes"]
NOZZLE_CUTS = (0.1, 0.2, 0.3, 0.5)


def made_up_result(failed: int) -> dict[str, Any]:
    """A controller whose first `failed` seeds crashed."""
    return flight_check.controller_result(
        [
            {
                "seed": seed,
                "success": seed >= failed,
                "crash_cause": "Roof" if seed < failed else None,
                "air_used_kg": 2.0,
            }
            for seed in range(EPISODES)
        ]
    )


def test_a_car_mujoco_broke_fails_the_check(monkeypatch):
    report = json.dumps({"summary": {"simulator_faults": 1}, "episodes": []})
    monkeypatch.setattr(flight_check, "run_mujoco_eval", lambda *_args, **_kwargs: report)

    with pytest.raises(ValueError, match="pd: MuJoCo broke the car in 1 runs"):
        flight_check.fly_controllers("{}", "{}")


def made_up_report(pd_failed: int = 100, ai_failed: int = 100) -> dict[str, Any]:
    return {
        **{key: "same" for key in flight_check.HASH_FIELDS},
        "platform": "Test",
        "git_sha": "abc",
        "settings": dict(flight_check.SETTINGS),
        "controllers": {"pd": made_up_result(pd_failed), "ai": made_up_result(ai_failed)},
    }


@pytest.mark.parametrize(("lost", "failed"), [(0, []), (30, []), (31, ["pd"])])
def test_a_controller_fails_when_it_loses_more_than_three_points(
    lost: int, failed: list[str]
) -> None:
    baseline = made_up_report()

    assert flight_check.failed_controllers(baseline, made_up_report(pd_failed=100 + lost)) == failed


def test_the_ai_alone_can_fail_while_pd_improves() -> None:
    report = made_up_report(pd_failed=0, ai_failed=200)

    assert flight_check.failed_controllers(made_up_report(), report) == ["ai"]


def test_the_comparison_shows_figures_changed_seeds_and_changed_hashes() -> None:
    report = made_up_report(pd_failed=103) | {"physics_hash": "new"}

    text = flight_check.comparison(made_up_report(), report)

    assert "success 897/1000 (89.7%), crashes: Roof 103, mean air used 2.00 kg" in text
    assert "seeds changed: 3" in text
    assert "seeds changed: 0" in text
    assert "physics_hash differs: baseline same, now new" in text
    assert "policy_hash differs" not in text


def test_linux_uses_its_own_baseline_once_it_exists(tmp_path: Path) -> None:
    assert flight_check.baseline_path("Linux", tmp_path) == tmp_path / "macos.json"

    (tmp_path / "linux.json").write_text("{}")

    assert flight_check.baseline_path("Linux", tmp_path) == tmp_path / "linux.json"
    assert flight_check.baseline_path("Darwin", tmp_path) == tmp_path / "macos.json"


def test_a_platform_without_a_baseline_cannot_update_one() -> None:
    with pytest.raises(ValueError, match="Windows"):
        flight_check.own_baseline_path("Windows")


def test_a_written_report_reads_back_with_one_line_per_seed(tmp_path: Path) -> None:
    report = made_up_report()

    flight_check.write_report(report, tmp_path / "report.json")

    assert flight_check.read_baseline(tmp_path / "report.json") == report
    text = (tmp_path / "report.json").read_text()
    assert '\n    {"seed": 0, "success": false, "crash_cause": "Roof"},\n' in text


@pytest.mark.parametrize(
    ("break_it", "problem"),
    [
        (lambda b: b.pop("controllers"), "cannot read"),
        (lambda b: b.pop("physics_hash"), "lacks physics_hash"),
        (lambda b: b["settings"].update(stage="B"), "this check flies"),
        (lambda b: b["controllers"].pop("ai"), "holds ['pd']"),
        (lambda b: b["controllers"]["pd"]["episodes"].pop(), "pd's seeds 0 to 999"),
        (lambda b: b["controllers"]["ai"]["episodes"][0].update(success=1), "cannot read"),
        (lambda b: b["controllers"]["ai"]["summary"].clear(), "cannot read"),
    ],
)
def test_an_unusable_baseline_is_refused(
    tmp_path: Path, break_it: Callable[[dict[str, Any]], object], problem: str
) -> None:
    baseline = made_up_report()
    break_it(baseline)
    (tmp_path / "macos.json").write_text(json.dumps(baseline))

    with pytest.raises(ValueError, match=re.escape(problem)):
        flight_check.read_baseline(tmp_path / "macos.json")


@pytest.fixture
def made_up_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The command with made-up flights: PD lost 31 runs since the baseline in `tmp_path`."""
    monkeypatch.setattr(flight_check, "BASELINE_DIR", tmp_path)
    monkeypatch.setattr(flight_check.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(flight_check, "flight_report", lambda _: made_up_report(pd_failed=131))
    flight_check.write_report(made_up_report(), tmp_path / "macos.json")
    return tmp_path


def test_a_failed_check_leaves_its_report(made_up_check: Path) -> None:
    out = made_up_check / "out" / "report.json"

    with pytest.raises(SystemExit, match="FAILED: pd success fell"):
        flight_check.main(["--out", str(out)])

    assert flight_check.read_baseline(out) == made_up_report(pd_failed=131)


def test_the_report_is_written_even_when_the_baseline_is_unreadable(made_up_check: Path) -> None:
    (made_up_check / "macos.json").write_text("not JSON")

    with pytest.raises(SystemExit) as stopped:
        flight_check.main(["--out", str(made_up_check / "report.json")])

    assert stopped.value.code == 2
    assert (made_up_check / "report.json").is_file()


def test_updating_the_baseline_makes_the_check_pass(
    made_up_check: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    flight_check.main(["--update-baseline"])
    flight_check.main([])

    assert capsys.readouterr().out.endswith("passed\n")


def weaker_nozzles(config_json: str, cut: float) -> str:
    """The sim config with every nozzle's `max_force_n` cut by the share `cut`."""
    config = json.loads(config_json)
    car, header, nozzles = config["vehicle_toml"].partition("[[thrusters.nozzles]]")
    nozzles, count = re.subn(
        r"(max_force_n = )([\d.]+)",
        lambda force: f"{force[1]}{float(force[2]) * (1 - cut)}",
        header + nozzles,
    )
    assert count == 10
    config["vehicle_toml"] = car + nozzles
    return json.dumps(config)


def test_weaker_nozzles_fail_the_check(record_property: Callable[[str, object], None]) -> None:
    """PD reads the same config, so it knows the nozzles are weaker; the AI does not."""
    pytest.importorskip("ninelives_mujoco", reason="cpp/ is not built")
    config_json = load_sim_config(flight_check.SETTINGS["mode"], flight_check.SETTINGS["stage"])
    policy_json = DEFAULT_POLICY_PATH.read_text()
    uncut = {"controllers": flight_check.fly_controllers(config_json, policy_json)}
    failed = {}
    for cut in NOZZLE_CUTS:
        weak = flight_check.fly_controllers(weaker_nozzles(config_json, cut), policy_json)
        failed[cut] = flight_check.failed_controllers(uncut, {"controllers": weak})
        successes = {name: weak[name]["summary"]["successes"] for name in weak}
        line = f"cut {cut:.0%}: successes {successes}, fails for {failed[cut]}"
        print(line)
        record_property(f"cut_{cut:.0%}", line)

    print(
        {name: uncut["controllers"][name]["summary"]["successes"] for name in uncut["controllers"]}
    )
    assert failed[0.5]

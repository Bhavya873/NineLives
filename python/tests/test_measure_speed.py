"""The training speed command: agreement, timing arithmetic and one tiny real run."""

import json

import pytest
import yaml

from ninelives import measure_speed
from ninelives.sim_config import REPO_ROOT


def runs(*speeds, memory=100):
    return [{"steps_per_second": s, "peak_memory_bytes": memory + s} for s in speeds]


def test_repeats_within_the_range_agree():
    row = measure_speed.summarize(64, runs(95, 100, 104))
    assert row["steps_per_second"] == 100
    assert row["spread"] == pytest.approx(0.09)
    assert row["agrees"]
    assert row["peak_memory_bytes"] == 204


def test_repeats_outside_the_range_do_not_agree():
    row = measure_speed.summarize(64, runs(90, 100, 101))
    assert row["spread"] == pytest.approx(0.11)
    assert not row["agrees"]


def test_enough_whole_updates_to_cover_min_steps():
    assert measure_speed.timed_updates(1_000_000, 64, 512) == 31
    assert measure_speed.timed_updates(1_000_000, 4096, 512) == 1
    assert measure_speed.timed_updates(1024, 2, 512) == 1


def test_warm_up_time_is_not_counted():
    assert measure_speed.timed_seconds([0.0, 50.0, 60.0], 70.0) == 20.0


def test_update_time_leaves_out_the_warm_up_and_the_rollouts():
    # Updates run 10-50 (warm-up), 52-55 and 59-70.
    starts, ends = [0.0, 50.0, 55.0], [10.0, 52.0, 59.0]
    assert measure_speed.update_seconds(starts, ends, 70.0) == 14.0


def test_peak_memory_is_in_bytes():
    assert measure_speed.peak_memory_bytes(2048, "Darwin") == 2048
    assert measure_speed.peak_memory_bytes(2048, "Linux") == 2048 * 1024


@pytest.mark.parametrize("args", [["--repeats", "1"], ["--min-steps", "0"], ["--cars", "0"]])
def test_values_below_the_minimum_are_refused(args, capsys):
    with pytest.raises(SystemExit):
        measure_speed.parse_args(["--cars", "2", *args])
    assert "must be at least" in capsys.readouterr().err


def test_a_tiny_real_run_writes_the_results_file(tmp_path):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw["ppo"].update(n_steps=16, batch_size=16, n_epochs=1)
    config = tmp_path / "tiny.yaml"
    config.write_text(yaml.safe_dump(raw))
    out = tmp_path / "speed.json"

    args = ["--cars", "2", "4", "--config", str(config), "--repeats", "2"]
    code = measure_speed.main([*args, "--min-steps", "100", "--out", str(out)])

    report = json.loads(out.read_text())
    # Tiny runs are noisy, so only the link between the exit code and the file is checked.
    assert code == (0 if all(row["agrees"] for row in report["results"]) else 1)
    assert report["config"] == "tiny.yaml"
    assert report["allowed_spread"] == 0.10
    assert report["machine"]["logical_cores"] > 0
    assert report["machine"]["total_memory_bytes"] > 0
    assert [row["cars"] for row in report["results"]] == [2, 4]
    # 16 steps a car per update: 4 updates of 2 cars, 2 updates of 4 cars.
    assert [row["repeats"][0]["steps"] for row in report["results"]] == [128, 128]
    for row in report["results"]:
        assert len(row["repeats"]) == 2
        assert row["steps_per_second"] > 0
        assert row["peak_memory_bytes"] > 10_000_000


def tiny_config(tmp_path):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw["ppo"].update(n_steps=16, batch_size=16, n_epochs=1)
    config = tmp_path / "tiny.yaml"
    config.write_text(yaml.safe_dump(raw))
    return config


def test_before_writes_both_reports_and_other_settings_are_refused(tmp_path, capsys):
    args = ["--cars", "2", "--config", str(tiny_config(tmp_path)), "--repeats", "2"]
    before, both = tmp_path / "before.json", tmp_path / "both.json"
    measure_speed.main([*args, "--min-steps", "100", "--out", str(before)])

    measure_speed.main([*args, "--min-steps", "100", "--before", str(before), "--out", str(both)])

    report = json.loads(both.read_text())
    assert report["before"] == json.loads(before.read_text())
    assert [row["cars"] for row in report["after"]["results"]] == [2]
    assert report["after"]["machine"]["performance_cores"] > 0

    capsys.readouterr()
    with pytest.raises(SystemExit):
        measure_speed.main([*args, "--min-steps", "200", "--before", str(before)])
    assert "min_steps" in capsys.readouterr().err


def test_a_combined_file_is_refused_as_before(tmp_path, capsys):
    combined = tmp_path / "both.json"
    combined.write_text(json.dumps({"before": {}, "after": {}}))

    with pytest.raises(SystemExit) as stopped:
        measure_speed.main(["--cars", "2", "--before", str(combined)])

    assert stopped.value.code == 2
    assert "already a combined before/after file" in capsys.readouterr().err


@pytest.mark.parametrize("key", ["cars", "config", "seed", "ppo", "min_steps"])
def test_each_differing_setting_is_named(key):
    report = {"config": "a.yaml", "seed": 0, "ppo": {"gamma": 0.99}, "min_steps": 100}
    before = {**report, "results": [{"cars": 2}]}
    assert measure_speed.differences(before, report, [2]) == []

    if key == "cars":
        assert measure_speed.differences(before, report, [4]) == ["cars"]
    else:
        assert measure_speed.differences({**before, key: "other"}, report, [2]) == [key]

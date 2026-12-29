"""The update speed command: the keep decision, its arguments and one tiny real run."""

import json

import pytest
import torch
import yaml

from ninelives import measure_update
from ninelives.sim_config import REPO_ROOT


def row(threads, update, spread=1.0, speed=1000.0):
    return {
        "torch_threads": threads,
        "update_seconds": update,
        "update_spread_seconds": spread,
        "steps_per_second": speed,
    }


DEFAULT = row(6, 40.0)


def test_the_fastest_clear_gain_is_chosen():
    candidates = [row(2, 35.0), row(4, 30.0), row(8, 45.0)]
    assert measure_update.chosen_threads(DEFAULT, candidates) == 4


@pytest.mark.parametrize(
    "candidate",
    [
        row(4, 39.0),  # gain equal to the spread
        row(4, 37.0, spread=4.0),  # gain within the candidate's own spread
        row(4, 30.0, speed=999.0),  # faster update, slower round
        row(4, 41.0),
    ],
)
def test_no_count_is_chosen_without_a_clear_gain(candidate):
    assert measure_update.chosen_threads(DEFAULT, [candidate]) is None


def test_a_summary_has_the_medians_and_the_spread_in_seconds():
    repeats = [
        {"update_seconds": seconds, "steps_per_second": speed}
        for seconds, speed in [(12.0, 90.0), (10.0, 110.0), (11.0, 100.0)]
    ]
    result = measure_update.summarize(4, repeats)
    assert result["update_seconds"] == 11.0
    assert result["update_spread_seconds"] == 2.0
    assert result["steps_per_second"] == 100.0


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--threads", "0"], "must be at least 1"),
        (["--threads", "2", "--repeats", "2"], "must be at least 3"),
        (["--threads", "2", "2"], "lists a number twice"),
        (["--threads", "2", "6"], "6 is the default"),
    ],
)
def test_bad_arguments_are_refused(args, message, capsys):
    with pytest.raises(SystemExit):
        measure_update.parse_args(["--cars", "2", *args], default_threads=6)
    assert message in capsys.readouterr().err


def test_a_tiny_real_run_uses_each_thread_count_and_writes_the_file(tmp_path):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw["ppo"].update(n_steps=16, batch_size=16, n_epochs=1)
    config = tmp_path / "tiny.yaml"
    config.write_text(yaml.safe_dump(raw))
    out = tmp_path / "update.json"
    default = torch.get_num_threads()
    other = 1 if default != 1 else 2

    args = ["--cars", "2", "--threads", str(other), "--config", str(config)]
    assert measure_update.main([*args, "--min-steps", "64", "--out", str(out)]) == 0

    report = json.loads(out.read_text())
    assert report["default_torch_threads"] == default
    assert report["chosen_torch_threads"] in (None, other)
    assert [result["torch_threads"] for result in report["results"]] == [default, other]
    for result in report["results"]:
        assert len(result["repeats"]) == 3
        for repeat in result["repeats"]:
            assert repeat["torch_threads"] == result["torch_threads"]
            assert 0 < repeat["update_seconds"] < repeat["seconds"]
    # The same seed and thread count learn the same weights.
    for result in report["results"]:
        assert len({repeat["policy_sha256"] for repeat in result["repeats"]}) == 1

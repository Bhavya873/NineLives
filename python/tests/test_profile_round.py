"""The profiling command: the split, the path shortening and one tiny real run."""

import json
import marshal
import pstats
import sys
from pathlib import Path

import pytest
import yaml

from ninelives import profile_round
from ninelives.sim_config import REPO_ROOT

STEP = ("~", 0, "<method 'step' of 'ninelives_sim.BatchedSim' objects>")
LOCK = ("~", 0, "<method 'acquire' of '_thread.lock' objects>")
TANH = ("~", 0, "<built-in method torch.tanh>")
MAX = ("~", 0, "<built-in method builtins.max>")
ABS = ("~", 0, "<built-in method builtins.abs>")
FORWARD = ("stable_baselines3/common/policies.py", 646, "forward")
TRAIN = ("stable_baselines3/ppo/ppo.py", 184, "train")
STEP_WAIT = ("ninelives/env.py", 102, "step_wait")
ON_STEP = ("ninelives/callbacks.py", 39, "_on_step")


def entry(own, cumulative=None, callers=None):
    """A `pstats` entry: one call with `own` seconds; callers map to their own seconds."""
    by_caller = {key: (1, 1, value, value) for key, value in (callers or {}).items()}
    return (1, 1, own, own if cumulative is None else cumulative, by_caller)


def sample_stats():
    return {
        FORWARD: entry(1.0, cumulative=3.0),
        TRAIN: entry(2.0),
        STEP_WAIT: entry(0.5),
        ON_STEP: entry(1.0),
        STEP: entry(4.0, callers={STEP_WAIT: 4.0}),
        LOCK: entry(0.25, callers={STEP_WAIT: 0.25}),
        TANH: entry(2.0, callers={FORWARD: 2.0}),
        # A C function called by Python and by another C function.
        ABS: entry(4.0, callers={STEP_WAIT: 1.0, MAX: 3.0}),
        MAX: entry(1.0, callers={ON_STEP: 1.0}),
    }


def test_c_time_is_charged_to_the_caller_and_the_largest_python_function_is_picked(tmp_path):
    profile_round.save_stats(sample_stats(), tmp_path / "small.prof")
    saved = pstats.Stats(str(tmp_path / "small.prof")).stats

    split = profile_round.analyze(saved, wall_seconds=16.0)

    seconds = {name: row["seconds"] for name, row in split["shares"].items()}
    assert seconds == {"simulation": 4.0, "network": 5.0, "python": 6.5, "waiting": 0.25}
    assert split["unaccounted"]["seconds"] == pytest.approx(0.25)
    parts = [*split["shares"].values(), split["unaccounted"]]
    assert sum(row["seconds"] for row in parts) == pytest.approx(16.0)
    assert sum(row["share"] for row in parts) == pytest.approx(1.0)
    # on_step: 1.0 of its own, max's 1.0 and the 3.0 abs spent under max.
    largest = split["largest_python_function"]
    assert (largest["file"], largest["function"]) == ("ninelives/callbacks.py", "_on_step")
    assert largest["seconds"] == pytest.approx(5.0)
    assert [row["seconds"] for row in split["top_costs"]] == pytest.approx([5.0, 4.0, 3.0])
    assert split["top_costs"][2]["cost"] == "network during the rollout"


def test_paths_are_shortened_in_functions_and_callers(tmp_path):
    torch_file = "/home/someone/.venv/lib/python3.12/site-packages/torch/optim/adam.py"
    ours = str(REPO_ROOT / "python/ninelives/env.py")
    stdlib = f"/opt/py/lib/python{sys.version_info.major}.{sys.version_info.minor}/queue.py"
    stats = {
        (torch_file, 1, "step"): entry(1.0, callers={(ours, 2, "step_wait"): 1.0}),
        (stdlib, 3, "get"): entry(1.0),
        ("/home/someone/a/x.py", 4, "f"): entry(1.0, callers={(ours, 2, "step_wait"): 1.0}),
        ("/home/someone/b/x.py", 4, "f"): entry(2.0, callers={(ours, 2, "step_wait"): 2.0}),
    }

    short = profile_round.shorten_paths(stats)

    assert set(short) == {("torch/optim/adam.py", 1, "step"), ("stdlib/queue.py", 3, "get"),
                          ("x.py", 4, "f")}  # fmt: skip
    assert list(short[("torch/optim/adam.py", 1, "step")][4]) == [
        ("ninelives/env.py", 2, "step_wait")
    ]
    assert short[("x.py", 4, "f")][:4] == (2, 2, 3.0, 3.0)
    assert short[("x.py", 4, "f")][4][("ninelives/env.py", 2, "step_wait")] == (2, 2, 3.0, 3.0)
    assert "someone" not in repr(short)


def test_a_tiny_real_run_writes_the_report_and_the_profile(tmp_path):
    raw = yaml.safe_load((REPO_ROOT / "configs/train/base.yaml").read_text())
    raw["ppo"].update(n_steps=16, batch_size=16, n_epochs=1)
    config = tmp_path / "tiny.yaml"
    config.write_text(yaml.safe_dump(raw))
    out = tmp_path / "profile.json"

    assert profile_round.main(["--cars", "2", "--config", str(config), "--out", str(out)]) == 0

    report = json.loads(out.read_text())
    profile = out.with_suffix(".prof")
    stats = pstats.Stats(str(profile)).stats
    names = {name for _, _, name in stats}
    assert {"collect_rollouts", "train", "step_wait"} <= names
    assert any("BatchedSim" in name for name in names)
    assert report["shares"]["simulation"]["seconds"] > 0
    assert report["shares"]["network"]["seconds"] > 0
    assert report["round_steps"] == 32
    assert set(report["rounds"]) == {"profiled", "unprofiled"}
    assert report["machine"]["torch_threads"] > 0
    # The report is what the saved profile gives.
    wall = report["rounds"]["profiled"]["round_seconds"]
    for key, value in profile_round.analyze(stats, wall).items():
        assert report[key] == value
    # No file in the profile is named by a full path.
    assert not any(Path(file).is_absolute() for file, _, _ in marshal.loads(profile.read_bytes()))
    assert str(Path.home()) not in out.read_text()
    assert str(Path.home()).encode() not in profile.read_bytes()

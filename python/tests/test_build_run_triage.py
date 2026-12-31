"""The Runs page's data (ninelives.build_run_triage): every packed value equals the MCAP
recording it came from, the folder is written whole or not at all, and the committed data
set still agrees with the results files. Skipped without the C++ build (CONTRIBUTING.md);
CI runs it in the MuJoCo job."""

import argparse
import json
from pathlib import Path

import numpy as np
import pytest

from ninelives.sim_config import REPO_ROOT
from ninelives_sim import text_hash

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mcap_protobuf")

from ninelives import build_run_triage as triage  # noqa: E402
from ninelives.eval import evaluate  # noqa: E402
from ninelives.mujoco_batch import car_urdf  # noqa: E402
from ninelives.recording import RecordRequest  # noqa: E402
from ninelives.replay_recording import read_run  # noqa: E402

SPECS = [triage.EvalSpec("Off", "off"), triage.EvalSpec("PD", "pd")]
EPISODES = 6
COMMITTED = REPO_ROOT / "web" / "public" / "runs"
RESULTS = REPO_ROOT / "results" / "mujoco"


def load(path: Path) -> dict:
    return json.loads(path.read_text())


def same(packed: list, recorded: list) -> None:
    """Equal as 32-bit floats, and equally many."""
    np.testing.assert_array_equal(np.float32(packed), np.float32(recorded))


def xyz(vector) -> list[float]:
    return [vector.x, vector.y, vector.z]


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("triage") / "data"
    triage.build(out, SPECS, episodes=EPISODES, shared_failures=1)
    return out


def test_every_packed_value_is_the_recorded_one(built: Path, tmp_path: Path) -> None:
    index = load(built / "index.json")
    seeds = tuple(index["recorded_seeds"])
    assert seeds
    recordings = tmp_path / "mcap"
    evaluate(
        "pd",
        "A",
        "realistic",
        EPISODES,
        0,
        simulator="mujoco",
        record=RecordRequest(seeds, recordings),
    )
    for seed in seeds:
        run = load(built / "runs" / "pd" / f"seed_{seed}.json")
        check_run(run, read_run(recordings / f"seed_{seed}.mcap"))


def check_run(run: dict, recording) -> None:
    topics: dict[str, list] = {}
    events = []
    for message in recording.messages:
        if message.topic == "/car/events":
            events.append({"step": message.step, "event": json.loads(message.decoded.json)})
        else:
            topics.setdefault(message.topic, []).append(message.decoded)
    steps = len(topics["/tf"])
    assert run["steps"] == steps
    assert run["events"] == events
    end = {
        "position_m": [v for m in topics["/tf"] for v in xyz(m.translation)],
        "rotation_xyzw": [v for m in topics["/tf"] for v in (*xyz(m.rotation), m.rotation.w)],
        "velocity_m_s": [v for m in topics["/car/velocity"] for v in xyz(m.linear_m_s)],
        "angular_velocity_rad_s": [
            v for m in topics["/car/velocity"] for v in xyz(m.angular_rad_s)
        ],
        "thrust_n": [v for m in topics["/car/thrusters"] for v in m.thrust_n],
        "air_kg": [m.air_kg for m in topics["/car/tank"]],
        "spin_rad_s": [w.spin_rad_s for m in topics["/car/wheels"] for w in m.wheels],
        "steering_rad": [m.steering_angle_rad for m in topics["/car/wheels"]],
        "ai_in_control": [m.ai_in_control for m in topics["/car/controller"]],
    }
    # These describe the start of their step: step i's are in message i + 1.
    start = {
        "suspension_m": [w.suspension_m for m in topics["/car/wheels"][1:] for w in m.wheels],
        "wheel_contact": [w.contact for m in topics["/car/wheels"][1:] for w in m.wheels],
        "accelerometer_m_s2": [
            v for m in topics["/car/sensors"][1:] for v in xyz(m.accelerometer_m_s2)
        ],
    }
    for name, values in {**end, **start}.items():
        same(run[name], values)
    assert len(run["contacts"]) == steps - 1
    assert any(run["contacts"]), "a run on the ground has contacts to compare"
    for packed, message in zip(run["contacts"], topics["/car/contacts"][1:], strict=True):
        same(packed, [v for c in message.contacts for v in (*xyz(c.position_m), *xyz(c.force_n))])
    plane = topics["/world/obstacles"][0].obstacles[0]
    assert run["obstacles"][0]["name"] == plane.name
    assert run["obstacles"][0]["shape"] == "plane"
    same(run["obstacles"][0]["position_m"], xyz(plane.position_m))


def test_the_index_names_the_car_and_the_evals(built: Path) -> None:
    index = load(built / "index.json")
    assert [entry["id"] for entry in index["evals"]] == ["off", "pd"]
    urdf = (built / index["car"]).read_text()
    assert index["car"] == f"car-{text_hash([urdf])}.urdf"
    assert index["car_model_hash"] == text_hash([urdf])


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["--dr", "--keep-mode"], {"randomize": True, "randomize_mode": False, "car": "current"}),
        (["--car", "reported"], {"randomize": False, "randomize_mode": True, "car": "reported"}),
    ],
)
def test_the_command_flies_and_records_the_cars_asked_for(tmp_path, options, expected) -> None:
    out = tmp_path / "data"
    evals = ["--eval", "Off=off", "--eval", "PD=pd", "--shared-failures", "1"]

    triage.main([*evals, "--episodes", "2", "--seed", "28620000", "--out", str(out), *options])

    index = load(out / "index.json")
    assert index["randomized"] is expected["randomize"]
    assert index["randomize_mode"] is expected["randomize_mode"]
    urdf = (out / index["car"]).read_text()
    assert urdf == car_urdf(expected["car"])
    assert index["recorded_seeds"]
    for seed in index["recorded_seeds"]:
        assert load(out / "runs" / "pd" / f"seed_{seed}.json")["steps"] > 0


def test_a_data_set_is_replaced_only_when_asked(built: Path) -> None:
    with pytest.raises(ValueError, match="--replace"):
        triage.build(built, SPECS, episodes=EPISODES)


def test_a_folder_of_other_files_is_never_replaced(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("keep me")
    with pytest.raises(ValueError, match="not a data set"):
        triage.build(tmp_path, SPECS, episodes=EPISODES, replace=True)
    assert (tmp_path / "notes.txt").read_text() == "keep me"


def test_a_failed_build_leaves_the_old_data_and_no_scraps(tmp_path: Path, monkeypatch) -> None:
    out = tmp_path / "data"
    out.mkdir()
    (out / "index.json").write_text("old")

    def fail(folder: Path, *_: object) -> None:
        (folder / "half").write_text("new")
        raise ValueError("the disk is full")

    monkeypatch.setattr(triage, "write_data", fail)
    with pytest.raises(ValueError, match="disk is full"):
        triage.build(out, SPECS, replace=True)
    assert [path.name for path in tmp_path.iterdir()] == ["data"]
    assert (out / "index.json").read_text() == "old"


@pytest.mark.parametrize("labels", [["PD"], ["PD", "pd"]])
def test_two_differently_named_evals_are_needed(tmp_path: Path, labels: list[str]) -> None:
    with pytest.raises(ValueError, match="two or more"):
        triage.build(tmp_path / "data", [triage.EvalSpec(label, "pd") for label in labels])


@pytest.mark.parametrize("text", ["pd", "=pd", "PD=", "PD=rapier", "PD=pd:", "!!=pd"])
def test_a_malformed_eval_is_refused(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        triage.parse_eval(text)


def test_an_eval_names_its_label_controller_and_policy() -> None:
    spec = triage.parse_eval("Hybrid (PD + AI)=hybrid:runs/x/policy.json")
    assert (spec.id, spec.controller) == ("hybrid-pd-ai", "hybrid")
    assert spec.policy == Path("runs/x/policy.json")


@pytest.mark.parametrize("key", ["stage", "car_model_hash", "mujoco_version", "seeds"])
def test_evals_of_other_drops_are_not_compared(key: str) -> None:
    first = load(RESULTS / "eval_pd_A_realistic.json")
    second = load(RESULTS / "eval_hybrid_A_realistic.json")
    triage.require_comparable({"a": first, "b": second})
    if key == "seeds":
        second["episodes"] = second["episodes"][1:]
    else:
        second[key] = "other"
    with pytest.raises(ValueError, match=key):
        triage.require_comparable({"a": first, "b": second})


def row(seed: int, success: bool, cause: str | None = None) -> dict:
    return {"seed": seed, "success": success, "crash_cause": cause}


def test_changed_seeds_and_the_first_shared_failures_are_chosen() -> None:
    first = [row(0, True), row(1, False, "stuck"), row(2, False), row(3, False), row(4, False)]
    second = [row(0, True), row(1, False, "hard_impact"), row(2, True), row(3, False)]
    second.append(row(4, False))
    reports = [{"episodes": first}, {"episodes": second}]
    assert triage.choose_seeds(reports, 1) == [1, 2, 3]
    assert triage.choose_seeds(reports, 0) == [1, 2]


@pytest.mark.parametrize(("committed", "result"), [("pd", "pd"), ("hybrid-pd-ai", "hybrid")])
def test_the_committed_reports_are_the_results_files(committed: str, result: str) -> None:
    shipped = load(COMMITTED / "evals" / f"{committed}.json")
    published = load(RESULTS / f"eval_{result}_A_realistic.json")
    for report in (shipped, published):
        del report["git_sha"]
    assert shipped == published


def test_every_committed_run_matches_its_report_row() -> None:
    index = load(COMMITTED / "index.json")
    reports = {e["id"]: load(COMMITTED / "evals" / f"{e['id']}.json") for e in index["evals"]}
    assert index["recorded_seeds"] == triage.choose_seeds(reports.values(), 10)
    assert text_hash([(COMMITTED / index["car"]).read_text()]) == index["car_model_hash"]
    for eval_id, report in reports.items():
        rows = {r["seed"]: r for r in report["episodes"]}
        files = {path.name for path in (COMMITTED / "runs" / eval_id).iterdir()}
        assert files == {f"seed_{seed}.json" for seed in index["recorded_seeds"]}
        for seed in index["recorded_seeds"]:
            run = load(COMMITTED / "runs" / eval_id / f"seed_{seed}.json")
            assert run["seed"] == seed
            assert run["steps"] == round(rows[seed]["duration_s"] * 120)
            crashes = [
                e["event"]["Crash"]["cause"]
                for e in run["events"]
                if isinstance(e["event"], dict) and "Crash" in e["event"]
            ]
            assert crashes == ([rows[seed]["crash_cause"]] if rows[seed]["crash_cause"] else [])

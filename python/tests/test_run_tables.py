"""The `samples` table of recorded runs (docs/run-analysis.md): its values are those the
official MCAP reader gives. Skipped without the C++ build (CONTRIBUTING.md); CI runs it in
the MuJoCo job."""

import hashlib
import json
import shutil
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from ninelives import run_tables
from ninelives.eval import evaluate, write_report
from ninelives.measure_run_tables import LAYOUTS, QUESTIONS, measure
from ninelives.recording import RecordRequest
from ninelives.replay_recording import Message, Run
from ninelives.run_samples import messages_by_step
from ninelives.run_schema import FACT_COLUMNS, arrow_schema
from ninelives.run_storage import RunStorage
from ninelives.run_tables import build_tables
from ninelives_sim import situation_names

pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mcap_protobuf")

from mcap.reader import make_reader  # noqa: E402
from mcap_protobuf.decoder import DecoderFactory  # noqa: E402

EPISODES = 4
RECORDED = (0, 2, 3)


@pytest.fixture(scope="module", params=["pd", "hybrid"])
def evaluated(request, tmp_path_factory) -> tuple[Path, Path]:
    """A report and the recordings of some of its runs, under one root."""
    root = tmp_path_factory.mktemp(request.param).resolve()
    recordings = root / "recordings" / "some"
    report = evaluate(
        request.param,
        "A",
        "realistic",
        EPISODES,
        0,
        simulator="mujoco",
        record=RecordRequest(RECORDED, recordings),
    )
    return write_report(report, root / "report"), recordings


def build(evaluated: tuple[Path, Path], root: Path) -> tuple[Path, Path]:
    """The tables of a copy of the recordings under `root`."""
    report, recordings = evaluated
    shutil.copytree(recordings, root / "recordings" / "some")
    storage = RunStorage(root.resolve(), limit_bytes=10**9)
    return build_tables(report, root / "recordings" / "some", storage)


def decoded(path: Path) -> dict[str, dict[int, list]]:
    """Each topic's messages by step, straight from the official reader."""
    topics: dict[str, dict[int, list]] = {}
    with path.open("rb") as file:
        reader = make_reader(file, decoder_factories=[DecoderFactory()])
        for _, channel, message, value in reader.iter_decoded_messages():
            topics.setdefault(channel.topic, {}).setdefault(message.sequence, []).append(value)
    return topics


def per_axis(name: str, unit: str, vector, axes: str = "xyz") -> dict:
    return {f"{name}_{axis}{unit}": getattr(vector, axis) for axis in axes}


def expected_step(topics: dict, step: int) -> dict:
    def only(topic: str):
        (message,) = topics[topic][step]
        return message

    pose, velocity = only("/tf"), only("/car/velocity")
    thrusters, tank, wheels = only("/car/thrusters"), only("/car/tank"), only("/car/wheels")
    sensors, controller = only("/car/sensors"), only("/car/controller")
    return {
        "step": step,
        "time_ns": pose.timestamp.ToNanoseconds(),
        **per_axis("position", "_m", pose.translation),
        **per_axis("rotation", "", pose.rotation, "xyzw"),
        **per_axis("linear_velocity", "_m_s", velocity.linear_m_s),
        **per_axis("angular_velocity", "_rad_s", velocity.angular_rad_s),
        "commanded": list(thrusters.commanded),
        "valve_command": list(thrusters.valve_command),
        "valve_opening": list(thrusters.valve_opening),
        "thrust_n": list(thrusters.thrust_n),
        "air_kg": tank.air_kg,
        "air_used_kg": tank.air_used_kg,
        "tank_idle_s": tank.idle_s,
        "thrust_gate": tank.thrust_gate,
        "wheel_contact": [wheel.contact for wheel in wheels.wheels],
        "suspension_m": [wheel.suspension_m for wheel in wheels.wheels],
        "suspension_m_s": [wheel.suspension_m_s for wheel in wheels.wheels],
        "wheel_spin_rad_s": [wheel.spin_rad_s for wheel in wheels.wheels],
        "steering_angle_rad": wheels.steering_angle_rad,
        "contacts": [
            {
                "part": contact.part,
                **per_axis("position", "_m", contact.position_m),
                **per_axis("force", "_n", contact.force_n),
                "distance_m": contact.distance_m,
            }
            for contact in only("/car/contacts").contacts
        ],
        **per_axis("accelerometer", "_m_s2", sensors.accelerometer_m_s2),
        **per_axis("gyro", "_rad_s", sensors.gyro_rad_s),
        **per_axis("orientation", "", sensors.orientation, "xyzw"),
        "ai_in_control": controller.ai_in_control,
        "policy_out_of_envelope": controller.policy_out_of_envelope,
        "has_allocation": controller.has_allocation,
        "requested_wrench": list(controller.requested_wrench),
        "predicted_wrench": list(controller.predicted_wrench),
        "saturated": list(controller.saturated),
        "iterations": controller.iterations,
        "thrusters_locked": controller.thrusters_locked,
        "events": [event.json for event in topics.get("/car/events", {}).get(step, [])],
    }


def test_samples_equal_what_the_official_reader_gives(evaluated, tmp_path, monkeypatch):
    # Several row groups, so that rows are also checked across their boundary.
    monkeypatch.setattr(run_tables, "RUNS_PER_ROW_GROUP", 2)
    runs_path, samples_path = build(evaluated, tmp_path)

    samples = pq.read_table(samples_path)

    assert samples.schema == arrow_schema("samples")
    assert pq.ParquetFile(samples_path).num_row_groups == 2
    expected = []
    for seed in RECORDED:
        topics = decoded(evaluated[1] / f"seed_{seed}.mcap")
        expected += [
            {"batch_id": runs_path.stem, "seed": seed, **expected_step(topics, step)}
            for step in sorted(topics["/tf"])
        ]
    assert samples.to_pylist() == expected
    assert any(row["contacts"] for row in expected) and any(row["events"] for row in expected)


def test_a_run_row_names_its_recording_only_if_it_has_one(evaluated, tmp_path):
    runs_path, _ = build(evaluated, tmp_path)

    table = pq.read_table(runs_path)

    assert table.schema == arrow_schema("runs")
    rows = table.to_pylist()
    report = json.loads(evaluated[0].read_text())
    for row, episode in zip(rows, report["episodes"], strict=True):
        assert {key: row[key] for key in episode} == episode
        assert row["policy_hash"] == report["policy_hash"]
        flown = report["physics_fingerprint"]
        assert (row["physics_fingerprint"], row["physics_fingerprint_platform"]) == (
            flown["hash"],
            flown["platform"],
        )
        assert row["generator_config_hash"] == report["scenarios_hash"]
        assert (row["randomize_mode"], row["obstacles_hash"]) == (True, None)
        if row["seed"] not in RECORDED:
            assert (row["mcap_path"], row["mcap_sha256"]) == (None, None)
            continue
        assert row["mcap_path"] == f"recordings/some/seed_{row['seed']}.mcap"
        data = (tmp_path / row["mcap_path"]).read_bytes()
        assert row["mcap_sha256"] == hashlib.sha256(data).hexdigest()


def test_an_older_report_takes_the_scenarios_hash_from_each_recording(evaluated, tmp_path):
    content = json.loads(evaluated[0].read_text())
    flown = content.pop("scenarios_hash")
    del content["randomize_mode"]
    report = tmp_path / "earlier.json"
    report.write_text(json.dumps(content))
    folder = tmp_path.resolve() / "recordings"
    shutil.copytree(evaluated[1], folder)

    runs_path, _ = build_tables(report, folder, RunStorage(tmp_path.resolve(), limit_bytes=1))

    for row in pq.read_table(runs_path).to_pylist():
        assert row["generator_config_hash"] == (flown if row["seed"] in RECORDED else None)
        assert row["randomize_mode"] is None


def test_facts_are_listed_for_every_run_and_measures_only_for_recorded_ones(evaluated, tmp_path):
    runs_path, _ = build(evaluated, tmp_path)

    report = json.loads(evaluated[0].read_text())
    for row, run in zip(pq.read_table(runs_path).to_pylist(), report["run_facts"], strict=True):
        assert row["landing_step"] == run["landing_step"]
        assert row["closing_speed_m_s"] == run["closing_speed_m_s"]
        assert {name: row[f"situation_{name}"] for name in situation_names()} == run["situations"]
        recorded = row["seed"] in RECORDED
        assert (row["hardest_contact_force_n"] is not None) == recorded
        assert (row["share_at_limit"] is not None) == recorded
        assert (row["ai_pd_switches"] is not None) == (recorded and report["controller"] != "pd")


def test_the_situation_columns_are_the_situations_counted():
    named = [name for name, _ in FACT_COLUMNS if name.startswith("situation_")]

    assert named == [f"situation_{name}" for name in situation_names()]


def test_a_report_made_without_run_facts_is_still_tabled(evaluated, tmp_path):
    content = json.loads(evaluated[0].read_text())
    del content["run_facts"]
    report = tmp_path / "earlier.json"
    report.write_text(json.dumps(content))
    folder = tmp_path.resolve() / "recordings"
    shutil.copytree(evaluated[1], folder)

    runs_path, _ = build_tables(report, folder, RunStorage(tmp_path.resolve(), limit_bytes=1))

    rows = pq.read_table(runs_path).to_pylist()
    assert {(row["landing_step"], row["closing_speed_m_s"]) for row in rows} == {(None, None)}
    assert {row["heading_error_at_landing_deg"] for row in rows} == {None}
    assert any(row["hardest_contact_force_n"] for row in rows)


def test_changed_car_files_leave_their_measures_empty_and_say_so(
    evaluated, tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(run_tables, "flown_inputs", lambda car, physics: None)

    runs_path, _ = build(evaluated, tmp_path)

    rows = pq.read_table(runs_path).to_pylist()
    assert {(row["share_at_limit"], row["dead_nozzles"]) for row in rows} == {(None, None)}
    assert "files changed since these runs" in caplog.text


def test_randomized_runs_and_their_recordings_are_tabled(tmp_path):
    root = tmp_path.resolve()
    recordings = root / "recordings" / "random"
    report = evaluate(
        "pd",
        "F",
        "realistic",
        2,
        28_620_000,
        randomize=True,
        simulator="mujoco",
        record=RecordRequest("all", recordings),
    )
    path = write_report(report, root / "report")

    runs_path, samples_path = build_tables(path, recordings, RunStorage(root, limit_bytes=10**9))

    rows = pq.read_table(runs_path).to_pylist()
    assert [(row["randomized"], bool(row["mcap_path"])) for row in rows] == [(True, True)] * 2
    assert set(pq.read_table(samples_path)["seed"].to_pylist()) == {28_620_000, 28_620_001}


def test_building_a_recorded_batch_again_gives_the_same_rows(evaluated, tmp_path):
    first = build(evaluated, tmp_path / "one")
    second = build(evaluated, tmp_path / "two")

    assert [path.name for path in first] == [path.name for path in second]
    for one, two in zip(first, second, strict=True):
        assert pq.read_table(one).equals(pq.read_table(two))


def other_result(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["episodes"][RECORDED[-1]]["saves"] += 1
    report.write_text(json.dumps(content))


def other_commit(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["git_sha"] = "0" * 40
    report.write_text(json.dumps(content))


def boosted(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["boost"] = True
    report.write_text(json.dumps(content))


def forced(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["outside_forces"] = {"strength": 0.5, "wind": True, "shoves": True}
    report.write_text(json.dumps(content))


def other_scenarios(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["scenarios_hash"] = "0" * 16
    report.write_text(json.dumps(content))


def other_draw_mode(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["randomize_mode"] = False
    report.write_text(json.dumps(content))


def facts_out_of_order(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["run_facts"].reverse()
    report.write_text(json.dumps(content))


def broken_car(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["episodes"][-1]["simulator_fault"] = True
    report.write_text(json.dumps(content))


def randomized(report: Path, recordings: Path) -> None:
    content = json.loads(report.read_text())
    content["randomized"] = True
    report.write_text(json.dumps(content))


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (other_result, "differs from the report in result"),
        (other_commit, "differs from the report in git_sha"),
        (randomized, "differs from the report in randomized"),
        (other_scenarios, "differs from the report in generator_config_hash"),
        (other_draw_mode, "differs from the report in randomize_mode"),
        (boosted, "held Boost"),
        (forced, "flew outside forces"),
        (broken_car, "has runs MuJoCo broke"),
        (facts_out_of_order, "run_facts does not list"),
        (lambda _, folder: (folder / "seed_9.mcap").touch(), "that the report does not"),
        (lambda _, folder: (folder / "seed_1.mcap.partial").touch(), "unfinished"),
        (lambda _, folder: (folder / "extra.mcap").touch(), "not named"),
        (lambda _, folder: (folder / "seed_0.mcap").write_bytes(b"half"), "not a complete"),
        (lambda _, folder: [path.unlink() for path in folder.iterdir()], "holds no recordings"),
    ],
)
def test_recordings_that_do_not_belong_to_the_report_are_refused(
    evaluated, tmp_path, break_it, message
):
    report = Path(shutil.copy(evaluated[0], tmp_path / "report.json"))
    folder = tmp_path.resolve() / "recordings"
    shutil.copytree(evaluated[1], folder)
    break_it(report, folder)

    with pytest.raises(ValueError, match=message):
        build_tables(report, folder, RunStorage(tmp_path.resolve(), limit_bytes=1))

    assert not list(tmp_path.rglob("*.parquet")) and not list(tmp_path.rglob("*.tmp"))


def test_recordings_outside_the_root_are_refused(evaluated, tmp_path):
    with pytest.raises(ValueError, match="is outside"):
        build_tables(*evaluated, RunStorage(tmp_path.resolve(), limit_bytes=1))


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ([("/tf", 2)], "/tf skips or repeats step 2"),
        ([("/tf", 1), ("/tf", 1)], "/tf skips or repeats step 1"),
        ([("/tf", 1)], "different numbers of steps"),
    ],
)
def test_a_run_that_lacks_a_step_is_refused(steps, message):
    run = Run({}, [Message(topic, step, b"", None) for topic, step in steps])

    with pytest.raises(ValueError, match=message):
        messages_by_step(run)


def test_the_comparison_times_every_layout_on_every_question():
    result = measure(episodes=12, repeats=2)

    assert tuple(result["layouts"]) == LAYOUTS
    assert tuple(result["questions"]) == QUESTIONS
    assert all(len(result["layouts"][layout]["build"]["seconds"]) == 2 for layout in LAYOUTS[1:])
    assert all(
        len(times["seconds"]) == 2
        for question in result["questions"].values()
        for times in question.values()
    )

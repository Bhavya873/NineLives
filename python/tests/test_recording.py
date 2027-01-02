"""Recorded runs (docs/recording.md): the official MCAP reader gives back the values that
were flown, recording changes no result, a run flown again matches step for step and
records to the same bytes, on randomized cars and their own courses too, a file from
before that still replays, and a failed write leaves nothing that looks complete.
Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import json
import os
import platform
import re
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import numpy as np
import pytest

from ninelives import eval as eval_module
from ninelives import measure_recording, sim_config
from ninelives.eval import evaluate
from ninelives.measure_recording import summarize
from ninelives.recording import EARLIER_DEFAULTS, RecordRequest, parse_choice
from ninelives.sim_config import load_sim_config
from ninelives_sim import MujocoEval, mujoco_control_fields, mujoco_row_fields, nozzle_names

ninelives_mujoco = pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mcap_protobuf")

from mcap.reader import make_reader  # noqa: E402
from mcap.writer import Writer  # noqa: E402
from test_mujoco_courses import RAMP_AND_BOXES, course_json  # noqa: E402

from ninelives.build_run_triage import pack_obstacle  # noqa: E402
from ninelives.mujoco_batch import MujocoCars, car_urdf  # noqa: E402
from ninelives.replay_recording import MUST_MATCH, NEEDED, read_run, replay  # noqa: E402
from ninelives.replay_recording import main as replay_main  # noqa: E402

EPISODES = 4
EARLIER_RECORDING = Path(__file__).parent / "data" / "recording_v1_before_drawn_cars.mcap"
SAMPLED = ("thrusters", "sensors", "wheels", "tank", "contacts")


def record(directory: Path, choice="all", controller="pd", episodes=EPISODES, **options):
    """A recorded eval, on stage A unless `stage` says otherwise; the report. Other options
    are `evaluate`'s."""
    request = RecordRequest(choice, directory, options.pop("baseline", None))
    return evaluate(
        controller,
        options.pop("stage", "A"),
        options.pop("mode", "realistic"),
        episodes,
        options.pop("first_seed", 0),
        simulator="mujoco",
        record=request,
        **options,
    )


def files(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def by_topic(path: Path) -> dict[str, list]:
    """Each topic's decoded messages, in order."""
    topics: dict[str, list] = {}
    for message in read_run(path).messages:
        topics.setdefault(message.topic, []).append(message.decoded)
    return topics


def xyz(vector) -> list[float]:
    return [vector.x, vector.y, vector.z]


def xyzw(quaternion) -> list[float]:
    return [quaternion.x, quaternion.y, quaternion.z, quaternion.w]


def fields_of(row: np.ndarray, layout: list[tuple[str, int]]) -> dict[str, np.ndarray]:
    ends = np.cumsum([width for _, width in layout])
    return {name: row[end - width : end] for (name, width), end in zip(layout, ends, strict=True)}


def fly_by_hand(controller: str, policy_json: str | None) -> list[list[dict]]:
    """The same eval flown without the recorder, keeping every car's steps."""
    config = load_sim_config()
    flights = MujocoEval(controller, config, EPISODES, 0, policy_json)
    cars = MujocoCars(EPISODES, config, threads=2)
    cars.place(flights)
    steps: list[list[dict]] = [[] for _ in range(EPISODES)]
    while flights.stepping():
        commands, active = flights.begin_physics_step()
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
        control, events = flights.control_records(active)
        for car in np.flatnonzero(active):
            steps[car].append(
                {
                    "row": fields_of(cars.rows[car].copy(), mujoco_row_fields()),
                    "control": fields_of(control[car], mujoco_control_fields()),
                    "throttles": commands[car, :10].copy(),
                    "events": [json for owner, json in events if owner == car],
                }
            )
    return steps


def floats(values) -> np.ndarray:
    return np.asarray(values, np.float32)


def check_step(index: int, step: dict, topics: dict[str, list]) -> None:
    """Every value of one step that the batch's row and the rules also hold."""
    row, control = step["row"], step["control"]
    transform = topics["/tf"][index]
    assert (transform.parent_frame_id, transform.child_frame_id) == ("world", "car")
    stamp = transform.timestamp.seconds * 1_000_000_000 + transform.timestamp.nanos
    assert stamp == (index + 1) * 1_000_000_000 // 120
    np.testing.assert_array_equal(floats(xyz(transform.translation)), row["position_m"])
    np.testing.assert_array_equal(floats(xyzw(transform.rotation)), row["rotation_xyzw"])
    velocity = topics["/car/velocity"][index]
    np.testing.assert_array_equal(floats(xyz(velocity.linear_m_s)), row["linear_velocity_m_s"])
    np.testing.assert_array_equal(
        floats(xyz(velocity.angular_rad_s)), row["angular_velocity_rad_s"]
    )
    thrusters = topics["/car/thrusters"][index]
    np.testing.assert_array_equal(floats(thrusters.commanded), control["commanded_throttles"])
    np.testing.assert_array_equal(floats(thrusters.valve_command), step["throttles"])
    np.testing.assert_array_equal(floats(thrusters.valve_opening), row["valve_openings"])
    assert [thrust > 0 for thrust in thrusters.thrust_n] == list(row["valve_openings"] > 0)
    tank = topics["/car/tank"][index]
    assert (tank.air_kg, tank.air_used_kg, tank.idle_s) == (
        row["air_kg"][0],
        row["air_used_kg"][0],
        row["tank_idle_s"][0],
    )
    wheels = topics["/car/wheels"][index].wheels
    assert [wheel.contact for wheel in wheels] == list(row["wheel_contact"] == 1)
    np.testing.assert_array_equal(
        floats([wheel.suspension_m for wheel in wheels]), row["suspension_m"]
    )
    check_contacts(row, topics["/car/contacts"][index].contacts)
    check_controller(control, topics["/car/controller"][index])


def check_contacts(row: dict, contacts) -> None:
    """The row holds the body's and roof's contacts; the recording has the tyres' too."""
    count = int(row["contact_count"][0])
    expected = row["contacts"].reshape(-1, 9)[:count, :5]
    body = [c for c in contacts if c.part < 2]
    actual = floats([[*xyz(c.position_m), c.distance_m, c.part] for c in body]).reshape(-1, 5)
    np.testing.assert_array_equal(actual, expected)


def check_controller(control: dict, message) -> None:
    assert message.ai_in_control == bool(control["ai_in_control"][0])
    assert message.policy_out_of_envelope == bool(control["policy_out_of_envelope"][0])
    assert message.has_allocation == bool(control["has_allocation"][0])
    if message.has_allocation:
        for name in ("requested_wrench", "predicted_wrench"):
            np.testing.assert_array_equal(floats(getattr(message, name)), control[name])
        assert list(message.saturated) == list(control["saturated"] == 1)
        assert message.iterations == control["iterations"][0]
        assert message.thrusters_locked == bool(control["thrusters_locked"][0])


@pytest.mark.parametrize("controller", ["pd", "hybrid"])
def test_the_official_reader_gives_the_values_that_were_flown(tmp_path, controller):
    policy = eval_module.DEFAULT_POLICY_PATH.read_text() if controller == "hybrid" else None
    report = record(tmp_path, controller=controller)
    expected = fly_by_hand(controller, policy)

    assert files(tmp_path) == [f"seed_{seed}.mcap" for seed in range(EPISODES)]
    for seed, steps in enumerate(expected):
        path = tmp_path / f"seed_{seed}.mcap"
        topics = by_topic(path)
        assert len(topics["/tf"]) == len(steps)
        for index, step in enumerate(steps):
            check_step(index, step, topics)
        events = [message.json for message in topics.get("/car/events", [])]
        assert events == [event for step in steps for event in step["events"]]
        assert '"AirborneStart"' in events
        metadata = read_run(path).metadata
        assert json.loads(metadata["result"]) == report["episodes"][seed]
        assert metadata["seed"] == str(seed)
    used = [
        message.has_allocation for message in by_topic(tmp_path / "seed_0.mcap")["/car/controller"]
    ]
    assert any(used), "PD's allocation was never recorded"


def contact_values(part, position, force, distance) -> list[float]:
    return [part, *position, *force, distance]


def test_what_the_row_does_not_hold_is_the_cars_own(tmp_path):
    """Sensors, steering, spin, thrust, tank gate and every contact, against one car
    flown with the recorded valve commands."""
    record(tmp_path, choice=(2,))
    config = json.loads(load_sim_config())
    car = ninelives_mujoco.Simulator(
        urdf=car_urdf(),
        **{key: config[key] for key in ("vehicle_toml", "modes_toml", "scenarios_toml", "mode")},
    )
    flights = MujocoEval("pd", load_sim_config(), 1, 2)
    placement = flights.placements()[1][0]
    car.place(placement[:3], placement[3:7], placement[7:10], placement[10:13])
    topics = by_topic(tmp_path / "seed_2.mcap")

    # The placement's tank is full, as a new car's is, on stage A.
    seen = {"tyre force": False, "spin": False, "thrust": False}
    recorded = (topics[f"/car/{name}"] for name in SAMPLED)
    for thrusters, sensors, wheels, tank, contacts in zip(*recorded, strict=True):
        car.step(list(thrusters.valve_command))
        reading = car.sensors()
        sample = car.sample()
        assert list(thrusters.thrust_n) == sample.thrust_n
        assert tank.thrust_gate == sample.thrust_gate
        assert [wheel.spin_rad_s for wheel in wheels.wheels] == sample.wheel_spin_rad_s
        assert [
            contact_values(c.part, xyz(c.position_m), xyz(c.force_n), c.distance_m)
            for c in contacts.contacts
        ] == [
            contact_values(c.part, c.position_m, c.force_n, c.distance_m) for c in sample.contacts
        ]
        seen["tyre force"] |= any(c.part >= 2 and any(c.force_n) for c in sample.contacts)
        seen["spin"] |= any(sample.wheel_spin_rad_s)
        seen["thrust"] |= any(sample.thrust_n)
        assert xyz(sensors.accelerometer_m_s2) == reading.accelerometer_m_s2
        assert xyz(sensors.gyro_rad_s) == reading.gyro_rad_s
        assert xyzw(sensors.orientation) == reading.orientation_xyzw
        assert [wheel.suspension_m_s for wheel in wheels.wheels] == reading.suspension_m_s
        assert wheels.steering_angle_rad == car.steering_angle_rad
    assert all(seen.values()), f"the flight never showed: {seen}"


def test_a_file_names_what_flew_and_its_obstacles_and_compresses_with_zstd(tmp_path):
    report = record(tmp_path, choice=(1,))

    path = tmp_path / "seed_1.mcap"
    metadata = read_run(path).metadata
    for key in ("policy_hash", "controller_config_hash", "physics_hash", "car_model_hash"):
        assert metadata[key] == (report[key] or "none")
    assert metadata["mujoco_version"] == report["mujoco_version"]
    assert metadata["git_sha"] == report["git_sha"]
    assert len(metadata["generator_config_hash"]) == len(metadata["physics_hash"])
    (ground,) = by_topic(path)["/world/obstacles"][0].obstacles
    assert (ground.name, ground.shape, xyz(ground.position_m)) == ("ground", 0, [0, 0, 0])
    with path.open("rb") as file:
        summary = make_reader(file).get_summary()
    assert {chunk.compression for chunk in summary.chunk_indexes} == {"zstd"}


@pytest.mark.parametrize("controller", ["pd", "hybrid"])
def test_results_are_the_same_with_and_without_recording(tmp_path, controller):
    plain = evaluate(controller, "A", "realistic", EPISODES, 0, simulator="mujoco")

    assert record(tmp_path, controller=controller) == plain


def test_the_same_run_gives_the_same_bytes(tmp_path, monkeypatch):
    record(tmp_path / "all")
    monkeypatch.setattr(eval_module, "performance_cores", lambda: 1)
    record(tmp_path / "again")
    record(tmp_path / "alone", choice=(2,), episodes=1, first_seed=2)

    for name in files(tmp_path / "all"):
        assert (tmp_path / "again" / name).read_bytes() == (tmp_path / "all" / name).read_bytes()
    assert (tmp_path / "alone" / "seed_2.mcap").read_bytes() == (
        tmp_path / "all" / "seed_2.mcap"
    ).read_bytes()


def test_each_choice_keeps_its_runs(tmp_path):
    report = record(tmp_path / "all", episodes=12)
    failed = [row["seed"] for row in report["episodes"] if not row["success"]]
    assert 0 < len(failed) < 12

    record(tmp_path / "failed", choice="failed", episodes=12)
    report["episodes"][5]["success"] = not report["episodes"][5]["success"]
    report["episodes"][7]["crash_cause"] = "stuck"
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps(report))
    record(tmp_path / "changed", "changed", "pd", 12, baseline=baseline)
    record(tmp_path / "seeds", choice=parse_choice("7,3"), episodes=12)

    assert files(tmp_path / "failed") == sorted(f"seed_{seed}.mcap" for seed in failed)
    assert files(tmp_path / "changed") == ["seed_5.mcap", "seed_7.mcap"]
    assert files(tmp_path / "seeds") == ["seed_3.mcap", "seed_7.mcap"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"mode": "arcade"}, "another mode"),
        ({"simulator": "rapier"}, "another simulator"),
        ({"widened": "other"}, "another widened"),
        ({"outside_forces": {"strength": 0.5}}, "another outside_forces"),
        ({"episodes": []}, "does not hold exactly the seeds"),
        ({"episodes": None}, "cannot read the baseline"),
    ],
)
def test_a_baseline_of_another_eval_is_refused(tmp_path, changes, message):
    report = evaluate("pd", "A", "realistic", 2, 0, simulator="mujoco")
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps({**report, **changes}))

    with pytest.raises(ValueError, match=message):
        record(tmp_path / "out", "changed", episodes=2, baseline=baseline)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--record", "all"], "only simulator"),
        (["--simulator", "mujoco", "--record", "9"], "not in this eval"),
        (["--simulator", "mujoco", "--record", "1,1"], "twice"),
        (["--simulator", "mujoco", "--record", "most"], "record must be one of"),
        (["--simulator", "mujoco", "--record", "changed"], "baseline"),
        (["--simulator", "mujoco", "--baseline", "x.json"], "need --record"),
    ],
)
def test_the_command_line_refuses_a_recording_it_cannot_make(tmp_path, capsys, arguments, message):
    record_dir = ["--record-dir", str(tmp_path / "out")] if "--record" in arguments else []

    with pytest.raises(SystemExit) as exit_info:
        eval_module.main(
            ["--controller", "pd", "--episodes", "2", "--out", str(tmp_path), *arguments]
            + record_dir
        )

    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err
    assert not list(tmp_path.glob("eval_*"))


def test_a_folder_that_holds_recordings_is_refused_and_left_alone(tmp_path):
    record(tmp_path, choice=(0,))
    before = (tmp_path / "seed_0.mcap").read_bytes()

    with pytest.raises(ValueError, match="already holds recordings"):
        record(tmp_path, choice=(1,))

    assert files(tmp_path) == ["seed_0.mcap"]
    assert (tmp_path / "seed_0.mcap").read_bytes() == before


def rewrite(source: Path, target: Path, alter=lambda _, __, data: data, metadata=None) -> None:
    """A copy of a recording with `alter(topic, step, data)` as each message's data, a
    message for which it returns None left out, and, if given, `metadata(values)` as its
    metadata."""
    with source.open("rb") as file, target.open("wb") as out:
        reader = make_reader(file)
        writer = Writer(out)
        writer.start()
        schemas, channels = {}, {}
        for schema, channel, message in reader.iter_messages(log_time_order=False):
            data = alter(channel.topic, message.sequence, message.data)
            if data is None:
                continue
            if channel.topic not in channels:
                schemas[schema.name] = writer.register_schema(
                    schema.name, schema.encoding, schema.data
                )
                channels[channel.topic] = writer.register_channel(
                    channel.topic, channel.message_encoding, schemas[schema.name]
                )
            writer.add_message(
                channels[channel.topic],
                message.log_time,
                data,
                message.publish_time,
                message.sequence,
            )
        for entry in reader.iter_metadata():
            values = entry.metadata if metadata is None else metadata(dict(entry.metadata))
            writer.add_metadata(entry.name, values)
        writer.finish()


def test_a_recorded_run_flies_again_step_for_step(tmp_path):
    record(tmp_path, choice=(3,), controller="hybrid")

    assert replay(tmp_path / "seed_3.mcap") is None


def without_fields(source: Path, target: Path, fields: tuple[str, ...], **changed: object) -> None:
    """A copy of a recording as it was before result rows had `fields`, with `changed` in
    its row."""

    def alter(metadata: dict) -> dict:
        result = json.loads(metadata["result"])
        for name in fields:
            del result[name]
        return {**metadata, "result": json.dumps({**result, **changed})}

    rewrite(source, target, metadata=alter)


@pytest.mark.parametrize(
    "fields", [("body_touched", "settle_after_landing_s"), ("settle_after_landing_s",)]
)
def test_a_recording_from_before_a_newer_result_field_flies_again(tmp_path, fields):
    record(tmp_path, choice=(1,))
    without_fields(tmp_path / "seed_1.mcap", tmp_path / "older.mcap", fields)

    assert replay(tmp_path / "older.mcap") is None


def test_an_older_recordings_result_must_still_match(tmp_path):
    record(tmp_path, choice=(1,))
    source, older = tmp_path / "seed_1.mcap", tmp_path / "older.mcap"
    without_fields(source, older, ("body_touched",), air_used_kg=-1.0)

    assert "the result in the metadata differs" in replay(tmp_path / "older.mcap")


def test_a_recordings_body_touched_is_compared_when_it_holds_one(tmp_path):
    record(tmp_path, choice=(1,))

    def alter(metadata: dict) -> dict:
        result = json.loads(metadata["result"])
        result["body_touched"] = not result["body_touched"]
        return {**metadata, "result": json.dumps(result)}

    rewrite(tmp_path / "seed_1.mcap", tmp_path / "altered.mcap", metadata=alter)

    assert "the result in the metadata differs" in replay(tmp_path / "altered.mcap")


def test_a_changed_value_is_reported_with_its_step_and_topic(tmp_path):
    record(tmp_path, choice=(1,))

    def alter(topic: str, step: int, data: bytes) -> bytes:
        if (topic, step) != ("/car/tank", 40):
            return data
        return data[:-1] + bytes([data[-1] ^ 1])

    rewrite(tmp_path / "seed_1.mcap", tmp_path / "altered.mcap", alter)

    with pytest.raises(SystemExit, match="step 40, /car/tank differs"):
        replay_main([str(tmp_path / "altered.mcap")])


def test_a_run_from_another_car_is_refused_and_so_is_half_a_file(tmp_path, capsys):
    record(tmp_path, choice=(0,))
    path = tmp_path / "seed_0.mcap"
    data = path.read_bytes()
    run = read_run(path)
    changed = tmp_path / "other_car.mcap"
    with changed.open("wb") as out:
        writer = Writer(out)
        writer.start()
        writer.add_metadata("run", {**run.metadata, "car_model_hash": "another"})
        writer.finish()
    (tmp_path / "half.mcap").write_bytes(data[: len(data) // 2])
    with (tmp_path / "no_seed.mcap").open("wb") as out:
        writer = Writer(out)
        writer.start()
        writer.add_metadata("run", {k: v for k, v in run.metadata.items() if k != "seed"})
        writer.finish()

    for name, message in [
        ("no_seed.mcap", "its metadata lacks seed"),
        ("other_car.mcap", "car_model_hash changed"),
        ("half.mcap", "not a complete recording"),
    ]:
        with pytest.raises(SystemExit) as exit_info:
            replay_main([str(tmp_path / name)])
        assert exit_info.value.code == 2
        assert message in capsys.readouterr().err


def eval_command(tmp_path: Path, episodes: int) -> list[str]:
    return [
        "--controller",
        "pd",
        "--simulator",
        "mujoco",
        "--episodes",
        str(episodes),
        "--record",
        "all",
        "--record-dir",
        str(tmp_path / "runs"),
        "--out",
        str(tmp_path / "report"),
    ]


# 10 bytes: the first write, as each file is created, fails (it is 34 bytes).
# 20,000: the disk fills during the flight.
@pytest.mark.parametrize("limit_bytes", [10, 20_000])
def test_a_full_disk_is_a_clear_error_and_leaves_nothing(tmp_path, limit_bytes):
    # No file may grow past the limit, as on a full disk.
    script = (
        "import resource, signal, sys; from ninelives.eval import main; "
        "signal.signal(signal.SIGXFSZ, signal.SIG_IGN); "
        f"resource.setrlimit(resource.RLIMIT_FSIZE, ({limit_bytes},) * 2); main(sys.argv[1:])"
    )

    done = subprocess.run(
        [sys.executable, "-c", script, *eval_command(tmp_path, 8)], capture_output=True, text=True
    )

    assert done.returncode != 0
    assert "cannot write" in done.stderr
    assert files(tmp_path / "runs") == []
    assert not (tmp_path / "report").exists()


def test_a_killed_recording_leaves_only_partial_files(tmp_path):
    command = [sys.executable, "-m", "ninelives.eval", *eval_command(tmp_path, 1000)]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 60
    while not list((tmp_path / "runs").glob("*.partial")):
        assert process.poll() is None and time.monotonic() < deadline, "no file appeared"
        time.sleep(0.01)

    process.send_signal(signal.SIGKILL)
    process.wait()

    assert files(tmp_path / "runs")
    assert not list((tmp_path / "runs").glob("*.mcap"))


@pytest.mark.parametrize(("recorded_s", "meets"), [(10.4, True), (10.6, False)])
def test_the_measurement_says_whether_the_target_was_met(recorded_s, meets):
    off = [{"seconds": seconds} for seconds in (9.0, 10.0, 30.0)]
    on = [{"seconds": recorded_s, "bytes_per_run": 1000.0}] * 3

    summary = summarize(off, on)

    assert summary["slowdown"] == pytest.approx(recorded_s / 10.0 - 1)
    assert summary["meets_target"] is meets


# The first of the seeds set aside for recording (28,620,000 to 28,620,999).
DRAWN_SEED = 28_620_000


def drawn_of(path: Path) -> dict:
    return json.loads(read_run(path).metadata["drawn"])


def flights_of(stage: str, episodes: int, first_seed: int, randomize: bool = True) -> MujocoEval:
    config = load_sim_config(stage=stage, randomize=randomize)
    return MujocoEval("pd", config, episodes, first_seed)


def stuck_nozzle_seed() -> int:
    """The first of the recording seeds whose car has a nozzle stuck shut."""
    drawn = flights_of("A", 200, DRAWN_SEED).drawn_values_jsons()
    return next(
        DRAWN_SEED + index
        for index, values in enumerate(drawn)
        if json.loads(values)["stuck_nozzle"] is not None
    )


def course_of(path: Path) -> dict:
    (course,) = by_topic(path)["/world/course"]
    return json.loads(course.json)


def test_a_stage_f_recording_holds_its_own_course_and_flies_again(tmp_path):
    record(tmp_path, stage="F", randomize=True, episodes=2, first_seed=DRAWN_SEED)

    courses = flights_of("F", 2, DRAWN_SEED).course_jsons()
    paths = [tmp_path / f"seed_{DRAWN_SEED + index}.mcap" for index in range(2)]
    for path, course in zip(paths, courses, strict=True):
        assert course_of(path) == json.loads(course)
        assert [piece["type"] for piece in course_of(path)["pieces"]] == ["kick_plate"]
        assert replay(path) is None
    assert course_of(paths[0]) != course_of(paths[1])


def test_a_stage_a_recording_has_no_course(tmp_path):
    record(tmp_path, choice=(0,), episodes=1)

    assert "/world/course" not in by_topic(tmp_path / "seed_0.mcap")


@pytest.mark.parametrize("obstacle", ["slippery_patch", "split_grip_road"])
def test_a_recorded_slippery_run_keeps_its_grip_and_flies_again(tmp_path, obstacle):
    config = load_sim_config(stage="G")
    texts = MujocoEval("off", config, 100, 20_000_000, None).scenario_jsons()
    scenario = next(s for s in map(json.loads, texts) if s["obstacle"] == obstacle)
    seed = scenario["seed"]

    record(tmp_path, stage="G", episodes=1, first_seed=seed)

    path = tmp_path / f"seed_{seed}.mcap"
    patches = [p for p in course_of(path)["pieces"] if p["type"] == "slippery_patch"]
    assert patches and all(0.2 <= p["grip"] <= 0.5 for p in patches)
    assert course_of(path) == scenario["course"]
    assert replay(path) is None


def rotated(quaternion: list[float], vector: list[float]) -> np.ndarray:
    xyz_part, w = np.array(quaternion[:3]), quaternion[3]
    cross = 2 * np.cross(xyz_part, vector)
    return np.array(vector) + w * cross + np.cross(xyz_part, cross)


def same_points(actual: np.ndarray, expected: np.ndarray) -> None:
    """The same corners, in whatever order."""
    gaps = np.linalg.norm(actual[:, None] - expected[None], axis=2)
    assert gaps.min(axis=0).max() < 1e-4 and gaps.min(axis=1).max() < 1e-4


def test_a_courses_boxes_and_hulls_are_recorded_where_the_car_hits_them(tmp_path):
    config = load_sim_config(stage="F", widened=False)
    course = course_json(RAMP_AND_BOXES)
    flights = MujocoEval("off", config, 1, 0, course_json=course)
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    ((_, boxes, hulls, _),) = flights.placements()[4]
    recorder = cars.module.Recorder(cars.batch, tmp_path, [(0, 0, course)])
    cars.fly(flights, recorder)
    recorder.finish({0: dict.fromkeys(NEEDED, "")})

    topics = by_topic(tmp_path / "seed_0.mcap")
    obstacles = topics["/world/obstacles"][0].obstacles
    recorded_boxes = [o for o in obstacles if o.shape == 1]
    recorded_hulls = [o for o in obstacles if o.shape == 2]

    assert hulls and boxes
    assert (len(recorded_boxes), len(recorded_hulls)) == (len(boxes), len(hulls))
    for obstacle, box in zip(recorded_boxes, boxes, strict=True):
        np.testing.assert_allclose(xyz(obstacle.position_m), box[:3], atol=1e-5)
        np.testing.assert_allclose(xyz(obstacle.half_size_m), box[3:6], atol=1e-5)
    for obstacle, corners in zip(recorded_hulls, hulls, strict=True):
        in_world = [
            rotated(xyzw(obstacle.orientation), xyz(point)) + xyz(obstacle.position_m)
            for point in obstacle.points_m
        ]
        same_points(np.array(in_world), np.array(corners))
        packed = pack_obstacle(obstacle)
        assert packed["shape"] == "hull"
        assert len(packed["points_m"]) == 3 * len(obstacle.points_m)
    assert json.loads(topics["/world/course"][0].json) == json.loads(course)


@pytest.mark.parametrize("keep_mode", [False, True])
def test_a_random_car_with_a_stuck_nozzle_holds_its_values_and_flies_again(tmp_path, keep_mode):
    seed = stuck_nozzle_seed()
    options = {"randomize": True, "randomize_mode": not keep_mode}
    record(tmp_path, choice=(seed,), episodes=1, first_seed=seed, **options)
    path = tmp_path / f"seed_{seed}.mcap"
    drawn = drawn_of(path)
    name, healthy_n = drawn["stuck_nozzle"]
    nozzle = nozzle_names().index(name)

    # The car as cpp/ built it, which is not read from the metadata's source.
    config = load_sim_config(randomize=True, randomize_mode=not keep_mode)
    cars = MujocoCars(1, config, threads=1)
    cars.place(MujocoEval("pd", config, 1, seed))
    car = cars.batch.car(0)
    assert healthy_n > 0
    assert drawn["max_force_n"][name] == car["max_force_n"][nozzle] == 0
    forces = [drawn["max_force_n"][nozzle_name] for nozzle_name in nozzle_names()]
    np.testing.assert_array_equal(floats(forces), floats(car["max_force_n"]))
    for vector in ("center_of_mass_m", "inertia_kg_m2"):
        np.testing.assert_array_equal(floats(drawn[vector]), floats(car[vector]), vector)
    for recorded, built in [
        ("mass_kg", "mass_kg"),
        ("tyre_friction_slip", "friction_slip"),
        ("ground_friction", "ground_friction"),
        ("thrust_scale", "thrust_scale"),
        ("tank_capacity_kg", "tank_capacity_kg"),
        ("valve_time_constant_s", "valve_time_constant_s"),
        ("unlimited_air", "unlimited_air"),
    ]:
        assert np.float32(drawn[recorded]) == np.float32(car[built]), recorded
    assert drawn["wind_strength"] > 0
    if keep_mode:
        plain = json.loads(load_sim_config())
        mode = tomllib.loads(plain["modes_toml"])["realistic"]
        assert np.float32(drawn["thrust_scale"]) == np.float32(mode["thrust_scale"])
    thrusts = [message.thrust_n[nozzle] for message in by_topic(path)["/car/thrusters"]]
    assert thrusts and not any(thrusts)
    metadata = read_run(path).metadata
    assert (metadata["randomized"], metadata["randomize_mode"], metadata["car"]) == (
        "true",
        json.dumps(not keep_mode),
        "current",
    )
    assert replay(path) is None


@pytest.mark.parametrize("stage", ["C", "D", "E", "F"])
def test_a_batch_records_the_same_files_on_1_and_8_threads(tmp_path, monkeypatch, stage):
    for threads in (1, 8):
        monkeypatch.setattr(eval_module, "performance_cores", lambda threads=threads: threads)
        options = {"stage": stage, "randomize": True, "first_seed": DRAWN_SEED}
        record(tmp_path / str(threads), episodes=8, **options)

    assert len(files(tmp_path / "1")) == 8
    for name in files(tmp_path / "1"):
        assert (tmp_path / "1" / name).read_bytes() == (tmp_path / "8" / name).read_bytes()


def test_the_delay_and_noise_a_run_drew_are_the_ones_in_its_file(tmp_path, monkeypatch):
    # One possible delay, and a different size for each noise, so no two can be swapped.
    noise = {"gravity_dir": 0.011, "spin_rad_s": 0.022, "speed_m_s": 0.033, "height_m": 0.044}
    head, header, table = sim_config.scenarios_text(True).partition("[randomization.noise]")
    head, count = re.subn(
        r"^latency_control_steps = .*$", "latency_control_steps = [2, 2]", head, flags=re.M
    )
    assert count == 1
    for name, value in noise.items():
        table, count = re.subn(rf"^{name} = .*$", f"{name} = {value}", table, count=1, flags=re.M)
        assert count == 1, name
    text = head + header + table
    monkeypatch.setattr(sim_config, "scenarios_text", lambda widened: text)

    record(tmp_path, choice=(DRAWN_SEED,), episodes=1, first_seed=DRAWN_SEED, randomize=True)

    drawn = drawn_of(tmp_path / f"seed_{DRAWN_SEED}.mcap")
    assert drawn["latency_control_steps"] == 2
    for name, value in noise.items():
        assert np.float32(drawn[f"noise_{name}"]) == np.float32(value), name


def change_mass(values: dict) -> None:
    values["mass_kg"] += 1


def change_one_nozzle(values: dict) -> None:
    values["max_force_n"]["B_L"] += 1


def drop_the_delay(values: dict) -> None:
    del values["latency_control_steps"]


@pytest.mark.parametrize(
    ("change", "name"),
    [
        (change_mass, "mass_kg"),
        (change_one_nozzle, "max_force_n.B_L"),
        (drop_the_delay, "latency_control_steps"),
    ],
)
def test_a_changed_drawn_value_fails_the_replay_and_is_named(tmp_path, change, name):
    record(tmp_path, choice=(DRAWN_SEED,), episodes=1, first_seed=DRAWN_SEED, randomize=True)

    def alter(metadata: dict) -> dict:
        values = json.loads(metadata["drawn"])
        change(values)
        return {**metadata, "drawn": json.dumps(values)}

    rewrite(tmp_path / f"seed_{DRAWN_SEED}.mcap", tmp_path / "altered.mcap", metadata=alter)

    with pytest.raises(SystemExit, match=rf"drawn values differ.\n{name}: the file has"):
        replay_main([str(tmp_path / "altered.mcap")])


def test_a_refusal_for_a_changed_config_names_the_drawn_values_too(tmp_path, capsys):
    record(tmp_path, choice=(DRAWN_SEED,), episodes=1, first_seed=DRAWN_SEED, randomize=True)

    def alter(metadata: dict) -> dict:
        values = json.loads(metadata["drawn"])
        change_mass(values)
        return {**metadata, "drawn": json.dumps(values), "generator_config_hash": "another"}

    rewrite(tmp_path / f"seed_{DRAWN_SEED}.mcap", tmp_path / "altered.mcap", metadata=alter)

    with pytest.raises(SystemExit) as exit_info:
        replay_main([str(tmp_path / "altered.mcap")])

    assert exit_info.value.code == 2
    error = capsys.readouterr().err
    assert "generator_config_hash changed" in error
    assert "mass_kg: the file has" in error


def test_a_randomized_recording_without_its_values_is_refused(tmp_path):
    record(tmp_path, choice=(0,), episodes=1, randomize=True)
    rewrite(
        tmp_path / "seed_0.mcap",
        tmp_path / "altered.mcap",
        metadata=lambda values: {k: v for k, v in values.items() if k != "drawn"},
    )

    with pytest.raises(ValueError, match="lacks drawn"):
        read_run(tmp_path / "altered.mcap")


def test_the_reported_cars_recording_flies_again(tmp_path):
    record(tmp_path, choice=(0,), episodes=1, car="reported")

    path = tmp_path / "seed_0.mcap"
    assert read_run(path).metadata["car"] == "reported"
    assert replay(path) is None


def test_a_recording_made_before_drawn_cars_opens_and_flies_again(tmp_path):
    run = read_run(EARLIER_RECORDING)

    assert "randomized" not in run.metadata
    assert {message.topic for message in run.messages} >= {"/tf", "/world/obstacles"}
    # What today's configs and simulator would write for the same run.
    seed = int(run.metadata["seed"])
    record(
        tmp_path,
        choice=(seed,),
        controller=run.metadata["controller"],
        episodes=1,
        first_seed=seed,
        stage=run.metadata["stage"],
    )
    today = read_run(tmp_path / f"seed_{seed}.mcap").metadata
    changed = [key for key in MUST_MATCH if run.metadata[key] != today[key]]
    if changed:
        with pytest.raises(ValueError, match=f"{', '.join(changed)} changed"):
            replay(EARLIER_RECORDING)
        return
    difference = replay(EARLIER_RECORDING)
    if difference is not None and platform.system() != "Darwin":
        pytest.skip("replay is only the same on the machine and build that recorded")
    assert difference is None


def flown_wind_and_knock(seed: int) -> tuple[float, bool]:
    """A randomized Stage E run flown by hand: its wind strength, and whether a knock
    reached the car before it ended."""
    config = load_sim_config(stage="E", randomize=True)
    flights = MujocoEval("pd", config, 1, seed)
    cars = MujocoCars(1, config, threads=1)
    cars.place(flights)
    pieces = flights.course_jsons()[0]
    knocked = False
    while flights.stepping():
        commands, active = flights.begin_physics_step()
        cars.batch.step(commands, active, cars.rows)
        flights.finish_physics_step(cars.rows)
        # The push and twist; without a kick plate only a knock sets them.
        knocked = knocked or bool(active[0] and commands[0, 12:18].any())
    strength = json.loads(flights.drawn_values_jsons()[0])["wind_strength"]
    return strength, knocked and "kick_plate" not in pieces


def test_a_stage_c_run_over_parked_cars_flies_again(tmp_path):
    # Only Arcade draws car rows, on about half the seeds.
    config = load_sim_config("arcade", stage="C")
    courses = MujocoEval("pd", config, 50, DRAWN_SEED).course_jsons()
    seed = DRAWN_SEED + next(run for run, course in enumerate(courses) if "car_row" in course)
    record(tmp_path, choice=(seed,), episodes=1, first_seed=seed, stage="C", mode="arcade")

    assert replay(tmp_path / f"seed_{seed}.mcap") is None


def test_a_stage_e_run_with_wind_and_a_knock_flies_again(tmp_path):
    seed = next(
        seed
        for seed in range(DRAWN_SEED, DRAWN_SEED + 50)
        if (flown := flown_wind_and_knock(seed))[0] > 0.5 and flown[1]
    )
    options = {"stage": "E", "randomize": True, "first_seed": seed}
    record(tmp_path, choice=(seed,), episodes=1, **options)

    assert replay(tmp_path / f"seed_{seed}.mcap") is None


def test_a_run_with_boost_held_says_so_and_flies_again(tmp_path):
    report = record(tmp_path, choice=(0,), episodes=1, stage="C", boost=True)
    path = tmp_path / "seed_0.mcap"

    assert report["boost"] is True
    assert read_run(path).metadata["boost"] == "true"
    boosted = [message.valve_command[8] for message in by_topic(path)["/car/thrusters"]]
    assert max(boosted) == 1.0
    assert replay(path) is None


def test_an_earlier_stage_f_recording_is_not_asked_for_a_course(tmp_path):
    record(tmp_path, choice=(0,), episodes=1, stage="F")
    earlier = tmp_path / "earlier.mcap"
    new_keys = ("randomized", "randomize_mode", "car", "boost")
    rewrite(
        tmp_path / "seed_0.mcap",
        earlier,
        alter=lambda topic, _, data: None if topic == "/world/course" else data,
        metadata=lambda values: {k: v for k, v in values.items() if k not in new_keys},
    )

    assert replay(earlier) is None


@pytest.mark.parametrize("stage", ["A", "F"])
def test_random_cars_give_the_same_report_with_and_without_recording(tmp_path, stage):
    plain = evaluate("pd", stage, "realistic", 8, DRAWN_SEED, randomize=True, simulator="mujoco")

    options = {"stage": stage, "randomize": True, "first_seed": DRAWN_SEED}

    assert record(tmp_path, episodes=8, **options) == plain


def test_the_recording_measurement_times_all_three_cases(tmp_path):
    out = tmp_path / "speed.json"
    arguments = ["--before", os.environ.get("PYTHONPATH", ""), "--episodes", "2", "--repeats", "1"]

    try:
        measure_recording.main([*arguments, "--out", str(out)])
    except SystemExit as missed:  # two episodes are too few to meet the speed goal
        assert "missed" in str(missed)

    report = json.loads(out.read_text())
    assert report["first_seed"] == DRAWN_SEED
    assert list(report["cases"]) == [
        "stage_a_before",
        "stage_a_after",
        "stage_f_random_cars_after",
    ]
    for case in report["cases"].values():
        assert case["git_sha"] and case["seconds_with"] > 0 and case["seconds_without"] > 0
        assert case["without"][0]["load_average"] and case["with"][0]["bytes_per_run"] > 0


def test_a_file_carries_its_reports_fingerprint(tmp_path):
    report = record(tmp_path, choice=(1,))

    metadata = read_run(tmp_path / "seed_1.mcap").metadata

    assert report["physics_fingerprint"]["flights"]
    assert json.loads(metadata["physics_fingerprint"]) == report["physics_fingerprint"]


def test_a_file_from_before_fingerprints_loads_and_says_it_has_none():
    metadata = {**EARLIER_DEFAULTS, **read_run(EARLIER_RECORDING).metadata}

    assert metadata["physics_fingerprint"] == "no fingerprint"

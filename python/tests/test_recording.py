"""Recorded runs (docs/recording.md): the official MCAP reader gives back the values that
were flown, recording changes no result, a run flown again matches step for step and
records to the same bytes, and a failed write leaves nothing that looks complete.
Skipped without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from ninelives import eval as eval_module
from ninelives.eval import evaluate
from ninelives.measure_recording import summarize
from ninelives.recording import RecordRequest, parse_choice
from ninelives.sim_config import load_sim_config
from ninelives_sim import MujocoEval, mujoco_control_fields, mujoco_row_fields

ninelives_mujoco = pytest.importorskip("ninelives_mujoco")
pytest.importorskip("mcap_protobuf")

from mcap.reader import make_reader  # noqa: E402
from mcap.writer import Writer  # noqa: E402

from ninelives.mujoco_batch import MujocoCars, car_urdf  # noqa: E402
from ninelives.replay_recording import main as replay_main  # noqa: E402
from ninelives.replay_recording import read_run, replay  # noqa: E402

EPISODES = 4
SAMPLED = ("thrusters", "sensors", "wheels", "tank", "contacts")


def record(directory: Path, choice="all", controller="pd", episodes=EPISODES, **options):
    """A recorded eval on stage A; the report."""
    request = RecordRequest(choice, directory, options.pop("baseline", None))
    return evaluate(
        controller,
        "A",
        "realistic",
        episodes,
        options.pop("first_seed", 0),
        simulator="mujoco",
        record=request,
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
    expected = row["contacts"].reshape(-1, 8)[:count, :5]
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


def rewrite(source: Path, target: Path, alter) -> None:
    """A copy of a recording with `alter(topic, step, data)` as each message's data."""
    with source.open("rb") as file, target.open("wb") as out:
        reader = make_reader(file)
        writer = Writer(out)
        writer.start()
        schemas, channels = {}, {}
        for schema, channel, message in reader.iter_messages(log_time_order=False):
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
                alter(channel.topic, message.sequence, message.data),
                message.publish_time,
                message.sequence,
            )
        for metadata in reader.iter_metadata():
            writer.add_metadata(metadata.name, metadata.metadata)
        writer.finish()


def test_a_recorded_run_flies_again_step_for_step(tmp_path):
    record(tmp_path, choice=(3,), controller="hybrid")

    assert replay(tmp_path / "seed_3.mcap") is None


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

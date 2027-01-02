"""What Stages C and E and the wind add to the MuJoCo cars: Hop, Boost and their rules,
Chaos knocks, car rows and gusts, each against a speed change worked out by hand. Skipped
without the C++ build (CONTRIBUTING.md); CI runs it in the MuJoCo job."""

import json
import platform
import tomllib
from pathlib import Path

import numpy as np
import pytest

from ninelives.eval import evaluate
from ninelives.sim_config import REPO_ROOT, load_sim_config
from ninelives_sim import MujocoEpisodes, MujocoEval, mujoco_command_fields, mujoco_row_fields

ninelives_mujoco = pytest.importorskip("ninelives_mujoco")

from ninelives.mujoco_batch import MujocoCars  # noqa: E402

GRAVITY_M_S2 = 9.81
CONTROL_STEP_S = 1.0 / 60.0
# The plain car (configs/vehicle.toml): mass, and inertia about roll, yaw and pitch.
MASS_KG = 1800.0
INERTIA_KG_M2 = np.array([850.0, 3250.0, 2900.0])
# Parts of a car's command and row (`mujoco_command_fields`, `mujoco_row_fields`).
LIFT = slice(0, 4)
BOOST = slice(8, 10)
PUSH = slice(12, 15)
TWIST = slice(15, 18)
ROTATION = slice(3, 7)
VELOCITY = slice(7, 10)
SPIN = slice(10, 13)
VELOCITY_BEFORE = slice(13, 16)
SPIN_BEFORE = slice(16, 19)


def test_the_slices_above_are_the_layouts():
    for fields, expected in (
        (mujoco_command_fields(), {"push_n_s": PUSH, "angular_push_n_m_s": TWIST}),
        (
            mujoco_row_fields(),
            {
                "rotation_xyzw": ROTATION,
                "linear_velocity_m_s": VELOCITY,
                "angular_velocity_rad_s": SPIN,
                "linear_velocity_before_step_m_s": VELOCITY_BEFORE,
                "angular_velocity_before_step_rad_s": SPIN_BEFORE,
            },
        ),
    ):
        ends = np.cumsum([width for _, width in fields])
        slices = {
            name: slice(end - width, end) for (name, width), end in zip(fields, ends, strict=True)
        }
        assert {name: slices[name] for name in expected} == expected


class Cars:
    """A training batch on MuJoCo, flown one control step at a time."""

    def __init__(self, stage: str, seeds: list[int], mode: str = "realistic") -> None:
        config = load_sim_config(mode, stage)
        self.episodes = MujocoEpisodes(len(seeds), config, 0, 1)
        self.batch = MujocoCars(len(seeds), config, threads=2)
        self.episodes.reset(np.array(seeds, np.uint64))
        self.placements = self.episodes.placements()
        self.batch.batch.place(*self.placements)
        self.done = np.zeros(len(seeds), bool)

    def place(self, position: list[float], velocity: list[float]) -> None:
        """Car 0 put level at `position` with `velocity` and a full tank, in calm air. The
        rules see it there after its next physics step."""
        row = position + [0.0, 0.0, 0.0, 1.0] + velocity + [0.0, 0.0, 0.0, 260.0, 0.0]
        mask = np.arange(len(self.done)) == 0
        self.batch.batch.place(mask, np.tile(np.array(row, np.float32), (len(self.done), 1)))

    def step(self, throttles: float = 0.0, lift: float = 0.0, move=None) -> list[tuple]:
        """One control step; each physics step's (commands, rows). `move` runs after the
        rules have judged the step's start and before the physics."""
        action = np.full((len(self.done), 10), 2.0 * throttles - 1.0, np.float32)
        action[:, LIFT] = 2.0 * lift - 1.0
        self.episodes.start_step(action)
        if move is not None:
            move()
        steps = []
        while self.episodes.stepping():
            commands, active = self.episodes.begin_physics_step()
            self.batch.batch.step(commands, active, self.batch.rows)
            self.episodes.finish_physics_step(self.batch.rows)
            steps.append((commands.copy(), self.batch.rows.copy()))
        _, _, terminated, truncated, _ = self.episodes.finish_step()
        self.done |= terminated | truncated
        return steps


def driving_car() -> Cars:
    """One car on its wheels at the start of a Stage D course, whose driver never Hops."""
    return Cars("D", [0])


def press_hop(cars: Cars, lift: float = 0.0) -> tuple[float, int, np.ndarray]:
    """Settles the car on its wheels, presses Hop, and moves it high up, where its
    springs add nothing, for 0.6 s. The vertical speed gained beyond gravity, and the
    lift throttles of the second physics step and how many steps the Hop's push lasted."""
    start = list(cars.placements[1][0, :3])
    cars.episodes.hold_buttons([(False, False)])
    cars.step(move=lambda: cars.place(start, [0.0] * 3))
    for _ in range(19):
        cars.step()
    cars.episodes.hold_buttons([(True, False)])
    steps = cars.step(lift=lift, move=lambda: cars.place([start[0], 20.0, start[2]], [0.0] * 3))
    commanded = [command[0, LIFT].copy() for command, _ in steps]
    for _ in range(35):
        steps = cars.step(lift=lift)
        commanded += [command[0, LIFT].copy() for command, _ in steps]
    assert not cars.done[0]
    gained = float(steps[-1][1][0, VELOCITY][1]) + GRAVITY_M_S2 * 36 * CONTROL_STEP_S
    pushing = sum(bool(throttles[0] > 0.5) for throttles in commanded)
    return gained, pushing, commanded[1]


# The 0.40 s Hop counts down in f32 by 1/120 s a step, so it pushes on 49 steps, as in
# the game. Four 12,000 N nozzles at 0.75 for 49/120 s on 1,800 kg: 8.17 m/s. A controller
# holding 0.1 for the whole 0.6 s adds 4 x 12,000 x 0.1 x 0.6 / 1,800 = 1.6 m/s, once,
# less the 0.03 s its valves lag behind: 1.52 m/s.
HOP_STEPS = 49
HOP_GAIN_M_S = 4 * 12_000.0 * 0.75 * (HOP_STEPS / 120.0) / MASS_KG


@pytest.mark.parametrize(("lift", "extra_m_s"), [(0.0, 0.0), (0.1, 1.52)])
def test_a_hop_lifts_the_mujoco_car_by_the_speed_worked_out_by_hand(lift, extra_m_s):
    gained, pushing, commanded = press_hop(driving_car(), lift)

    assert pushing == HOP_STEPS
    np.testing.assert_allclose(commanded, 0.75 + lift, atol=1e-6)
    assert gained == pytest.approx(HOP_GAIN_M_S + extra_m_s, abs=0.1)


def test_a_second_hop_inside_the_cooldown_adds_nothing_and_a_later_one_works():
    cars = driving_car()

    # Presses come 0.93 s apart and the Realistic cooldown is 1.5 s: the second press is
    # inside it and the third is past it.
    gains = [press_hop(cars)[0] for _ in range(3)]

    assert gains == pytest.approx([HOP_GAIN_M_S, 0.0, HOP_GAIN_M_S], abs=0.1)


def test_boost_pushes_the_mujoco_car_by_the_speed_worked_out_by_hand():
    cars = driving_car()
    cars.episodes.hold_buttons([(False, True)])
    cars.step(move=lambda: cars.place([0.0, 20.0, 0.0], [0.0] * 3))
    for _ in range(11):
        steps = cars.step()
    start = steps[-1][1][0, VELOCITY]
    for _ in range(12):
        steps = cars.step()
    end = steps[-1][1][0, VELOCITY]

    np.testing.assert_allclose(steps[-1][0][0, BOOST], 1.0)
    # Two 8,000 N nozzles on 1,800 kg for 0.2 s: 1.78 m/s.
    change = np.linalg.norm((end - start) * [1.0, 0.0, 1.0])
    assert change == pytest.approx(2 * 8000.0 / MASS_KG * 0.2, abs=0.03)


# Boost fades from all to nothing over the last 10 m/s below 110 m/s.
@pytest.mark.parametrize(("speed_m_s", "share"), [(90.0, 1.0), (105.0, 0.5), (115.0, 0.0)])
def test_boost_fades_out_below_its_top_speed(speed_m_s, share):
    cars = driving_car()
    cars.episodes.hold_buttons([(False, True)])

    cars.step(move=lambda: cars.place([0.0, 20.0, 0.0], [speed_m_s, 0.0, 0.0]))
    commands = cars.step()[0][0]

    np.testing.assert_allclose(commands[0, BOOST], share, atol=0.05)


def test_hold_buttons_needs_one_pair_per_car():
    cars = Cars("A", [0, 1])

    with pytest.raises(ValueError, match="one \\(hop, boost\\) pair per car"):
        cars.episodes.hold_buttons([(True, False)])


def rotated_into_body(rotation_xyzw: np.ndarray, world: np.ndarray) -> np.ndarray:
    axis, w = -rotation_xyzw[:3], rotation_xyzw[3]
    cross = 2.0 * np.cross(axis, world)
    return world + w * cross + np.cross(axis, cross)


def test_a_knock_changes_the_mujoco_cars_speed_and_spin_once_by_its_push():
    cars = Cars("E", list(range(48)))
    # Without a kick plate on the course, every push is a knock.
    courses = MujocoEval("off", load_sim_config(stage="E"), 48, 0).course_jsons()
    plain = [car for car, course in enumerate(courses) if "kick_plate" not in course]
    previous = np.zeros_like(cars.batch.rows)
    knocks = np.zeros(48, int)
    # Past the last knock time (6 s), so each car's first episode has had all of its own.
    for step in range(390):
        for commands, rows in cars.step():
            for car in np.flatnonzero(~cars.done & np.isin(np.arange(48), plain)):
                push, twist = commands[car, PUSH], commands[car, TWIST]
                if step > 0 or previous[car].any():
                    # The speed the step started from against the last step's: only a
                    # knock moves it between them.
                    change = rows[car, VELOCITY_BEFORE] - previous[car, VELOCITY]
                    spin = rows[car, SPIN_BEFORE] - previous[car, SPIN]
                    rotation = previous[car, ROTATION]
                    np.testing.assert_allclose(change, push / MASS_KG, atol=1e-4)
                    np.testing.assert_allclose(
                        rotated_into_body(rotation, spin),
                        rotated_into_body(rotation, twist) / INERTIA_KG_M2,
                        atol=2e-3,
                    )
                    knocks[car] += bool(push.any() or twist.any())
            previous = rows

    assert knocks.sum() >= 5, "no knock was compared"
    assert knocks.max() <= 3


def test_touching_a_parked_car_fails_the_episode_and_touching_the_ground_does_not():
    # Only Arcade's higher hop clears a parked car, so only Arcade draws car rows.
    cars = Cars("C", list(range(32)), mode="arcade")
    car, boxes, _, _ = cars.placements[4][0]
    parked = boxes[0]
    over, roof = parked[0], parked[1] + parked[4]
    pair = Cars("C", [car, car], mode="arcade")
    placements = pair.placements[1].copy()
    # Both cars on their roofs, so the roof box lands: car 0 on the parked car, car 1 on
    # the road beside the row.
    placements[:, :3] = [[over, roof + 0.9, 0.0], [over, 1.5, 8.0]]
    placements[:, 3:7] = [1.0, 0.0, 0.0, 0.0]
    placements[:, 7:13] = 0.0
    pair.batch.batch.place(np.ones(2, bool), placements, courses=pair.placements[4])
    width = dict(mujoco_row_fields())["contacts"]
    touched, on_solid = np.zeros(2, bool), np.zeros(2, bool)

    for _ in range(40):
        for _, rows in pair.step():
            contacts = rows[:, -width:].reshape(2, -1, 9)
            touched |= contacts[:, :, 3:8].any(axis=(1, 2))
            on_solid |= (contacts[:, :, 8] == 1.0).any(axis=1)

    assert list(touched) == [True, True]
    assert list(on_solid) == [True, False]
    assert pair.done[0]


def winds_of(config: str, seeds: int) -> tuple:
    flights = MujocoEval("off", config, seeds, 0)
    return flights, flights.placements()


def test_each_car_gets_the_wind_its_episode_drew():
    config = load_sim_config(randomize=True)
    flights, placements = winds_of(config, 8)
    winds, seeds = placements[5], placements[6]
    drawn = [json.loads(text) for text in flights.drawn_values_jsons()]
    storm = tomllib.loads(json.loads(config)["scenarios_toml"])["wind"]["storm"]

    assert list(seeds) == list(range(8))
    for wind, values in zip(winds, drawn, strict=True):
        strength = values["wind_strength"]
        expected = [
            storm["mean_speed_m_s"] * strength,
            storm["gust_std_m_s"] * strength,
            storm["gust_time_constant_s"],
            values["wind_direction_yaw_rad"],
        ]
        np.testing.assert_allclose(wind, np.array(expected, np.float32), rtol=1e-6)


def drop(winds: np.ndarray | None, seeds: list[int], used: bool = False) -> np.ndarray:
    """The rows of cars dropped for 2 s in these winds (`used`: after another wind)."""
    cars = MujocoCars(len(seeds), load_sim_config(), threads=2)
    pose = [0.0, 80.0, 0.0, 0.0, 0.0, 0.0, 1.0, 10.0, 0.0, 0.0, 1.0, 0.5, 0.0, 260.0, 0.0]
    placements = np.tile(np.array(pose, np.float32), (len(seeds), 1))
    mask = np.ones(len(seeds), bool)
    commands = np.zeros((len(seeds), 18), np.float32)
    gale = np.tile(np.array([15.0, 5.0, 1.0, 1.0], np.float32), (len(seeds), 1))

    def fly() -> np.ndarray:
        rows = []
        for _ in range(240):
            cars.batch.step(commands, mask, cars.rows)
            rows.append(cars.rows.copy())
        return np.array(rows)

    if used:
        cars.batch.place(mask, placements, winds=gale, wind_seeds=np.full(len(seeds), 9, np.uint64))
        fly()
    if winds is None:
        cars.batch.place(mask, placements)
    else:
        cars.batch.place(mask, placements, winds=winds, wind_seeds=np.array(seeds, np.uint64))
    return fly()


def gusty(cars: int) -> np.ndarray:
    return np.tile(np.array([8.0, 4.0, 1.5, 0.7], np.float32), (cars, 1))


def test_the_wind_blows_the_car_towards_its_direction():
    # Steady air at 15 m/s towards yaw 0 (+X) and towards a quarter turn left (-Z).
    steady = np.array([[15.0, 0.0, 1.0, 0.0], [15.0, 0.0, 1.0, np.pi / 2]], np.float32)
    at_rest = [0.0, 80.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 260.0, 0.0]
    cars = MujocoCars(2, load_sim_config(), threads=2)
    mask = np.ones(2, bool)
    cars.batch.place(
        mask,
        np.tile(np.array(at_rest, np.float32), (2, 1)),
        winds=steady,
        wind_seeds=np.zeros(2, np.uint64),
    )

    for _ in range(240):
        cars.batch.step(np.zeros((2, 18), np.float32), mask, cars.rows)

    (x_of_x, _, z_of_x), (x_of_z, _, z_of_z) = cars.rows[:, VELOCITY]
    assert x_of_x > 0.05 and abs(z_of_x) < 0.2 * x_of_x
    assert z_of_z < -0.05 and abs(x_of_z) < 0.2 * -z_of_z


def calm_reference_path(system: str, machine: str) -> Path:
    """The rows flown before wind on this platform: their last digits differ between
    platforms, and PD's air use grows that difference past the limits below."""
    if system == "Darwin":
        return REPO_ROOT / "results/mujoco/eval_pd_D_realistic.json"
    if (system, machine) == ("Linux", "x86_64"):
        return REPO_ROOT / "results/mujoco/eval_pd_D_realistic_linux_x86_64.json"
    raise ValueError(
        f"no calm-run reference for {system} {machine}: there is one for macOS and Linux x86_64"
    )


def test_linux_x86_64_is_compared_with_its_own_rows():
    path = calm_reference_path("Linux", "x86_64")

    rows = [
        (row["seed"], row["success"], row["crash_cause"], row["duration_s"], row["air_used_kg"])
        for row in json.loads(path.read_text())["episodes"]
    ]

    assert path.name == "eval_pd_D_realistic_linux_x86_64.json"
    assert rows == [
        (1500000, True, None, 25.016666412353516, 24.345195770263672),
        (1500001, True, None, 26.28333282470703, 0.0),
        (1500002, True, None, 29.91666603088379, 71.82295227050781),
        (1500003, True, None, 17.549999237060547, 0.0),
        (1500004, True, None, 23.383333206176758, 27.820417404174805),
        (1500005, True, None, 26.983333587646484, 0.0),
        (1500006, True, None, 22.53333282470703, 0.0),
        (1500007, True, None, 22.941667556762695, 21.300861358642578),
    ]


@pytest.mark.parametrize("machine", ["arm64", "x86_64"])
def test_macos_is_compared_with_the_published_rows(machine):
    path = calm_reference_path("Darwin", machine)

    assert path == REPO_ROOT / "results/mujoco/eval_pd_D_realistic.json"


@pytest.mark.parametrize(
    ("system", "machine"), [("Linux", "aarch64"), ("Windows", "AMD64"), ("", "")]
)
def test_a_platform_without_reference_rows_is_refused(system, machine):
    with pytest.raises(ValueError, match=f"no calm-run reference for {system} {machine}"):
        calm_reference_path(system, machine)


def test_calm_runs_end_as_they_did_before_wind_was_added():
    # Rows flown before this simulator had wind (commit 8b611c8), on macOS and Linux x86_64.
    reference = calm_reference_path(platform.system(), platform.machine())
    published = json.loads(reference.read_text())
    seeds = 8

    report = evaluate("pd", "D", "realistic", seeds, 1_500_000, simulator="mujoco")

    for now, before in zip(report["episodes"], published["episodes"][:seeds], strict=True):
        assert (now["seed"], now["success"], now["crash_cause"]) == (
            before["seed"],
            before["success"],
            before["crash_cause"],
        )
        # Loose enough for another machine's arithmetic.
        assert now["duration_s"] == pytest.approx(before["duration_s"], abs=0.1)
        assert now["air_used_kg"] == pytest.approx(before["air_used_kg"], rel=0.01)


def test_a_calm_wind_gives_bit_for_bit_what_no_wind_gives():
    calm = np.array([[0.0, 0.0, 3.0, 2.5]], np.float32)

    np.testing.assert_array_equal(drop(calm, [3]), drop(None, [0]))


def test_after_a_windy_episode_a_placement_without_wind_is_calm():
    np.testing.assert_array_equal(drop(None, [0], used=True), drop(None, [0]))


def test_the_same_seed_repeats_the_gusts_and_another_does_not():
    first, again, other = drop(gusty(1), [5]), drop(gusty(1), [5]), drop(gusty(1), [6])

    np.testing.assert_array_equal(first, again)
    np.testing.assert_array_equal(drop(gusty(1), [5], used=True), first)
    assert np.abs(first - other).max() > 0.01
    assert np.abs(first - drop(None, [0])).max() > 0.1


@pytest.mark.parametrize(
    "wind", [[-1.0, 0.0, 1.0, 0.0], [1.0, 1.0, 0.0, 0.0], [1.0, 0.0, 1.0, np.nan]]
)
def test_a_wind_that_cannot_blow_is_refused(wind):
    with pytest.raises(ValueError, match="wind"):
        drop(np.array([wind], np.float32), [0])


def test_winds_and_their_seeds_come_together():
    cars = MujocoCars(1, load_sim_config(), threads=1)

    with pytest.raises(ValueError, match="both winds and wind_seeds"):
        cars.batch.place(np.ones(1, bool), np.zeros((1, 15), np.float32), winds=gusty(1))

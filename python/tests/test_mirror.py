"""The left-right mirror map and the mirror measurement. The flights are skipped without
the C++ build (CONTRIBUTING.md); CI runs them in the MuJoCo job."""

import numpy as np
import pytest

from ninelives.compare import PairedCell, paired_difference_interval
from ninelives.mirror import (
    mirror_cars,
    mirror_nozzles,
    mirror_observations,
    mirror_states,
    mirror_wheels,
    mirror_winds,
)
from ninelives.sim_config import load_sim_config
from ninelives_sim import MujocoEval, mujoco_car_fields, obs_spec

CAR_WIDTH = sum(width for _, width in mujoco_car_fields())
WIDTHS = {
    mirror_states: 13,
    mirror_observations: len(obs_spec()),
    mirror_nozzles: 10,
    mirror_wheels: 4,
    mirror_cars: CAR_WIDTH,
}


def rows(width: int) -> np.ndarray:
    return np.random.default_rng(0).uniform(-1, 1, (3, width)).astype(np.float32)


@pytest.mark.parametrize("mirror", WIDTHS, ids=lambda mirror: mirror.__name__)
def test_mirroring_twice_gives_the_start_back(mirror):
    values = rows(WIDTHS[mirror])

    once = mirror(values)

    assert not np.array_equal(once, values)
    np.testing.assert_array_equal(mirror(once), values)


def test_mirroring_a_wind_twice_gives_it_back():
    winds = np.array([[5.0, 0.0, 1.5, 0.3]], np.float32)

    np.testing.assert_array_equal(mirror_winds(mirror_winds(winds)), winds)


def test_a_state_flips_z_and_the_turns_about_x_and_y():
    state = np.arange(1, 14, dtype=np.float32)[None]

    mirrored = mirror_states(state)[0]

    assert mirrored.tolist() == [1, 2, -3, -4, -5, 6, 7, 8, 9, -10, -11, -12, 13]


def test_each_observation_value_comes_from_the_other_side():
    observation = np.arange(1, 44, dtype=np.float32)[None]
    # Index: (index it comes from, sign); every other value stays.
    changed = {index: (index, -1) for index in (2, 3, 4, 8, 25, 41)}
    for left in (10, 12, 14, 16, 31, 33, 39):
        changed[left], changed[left + 1] = (left + 1, 1), (left, 1)
    for left, right in ((35, 37), (36, 38)):
        changed[left], changed[right] = (right, 1), (left, 1)
    expected = [
        sign * observation[0, source]
        for source, sign in (changed.get(index, (index, 1)) for index in range(43))
    ]

    assert mirror_observations(observation)[0].tolist() == expected


def test_nozzles_and_wheels_swap_sides():
    nozzles = np.arange(10)[None]
    wheels = np.arange(4)[None]

    assert mirror_nozzles(nozzles)[0].tolist() == [1, 0, 3, 2, 6, 7, 4, 5, 9, 8]
    assert mirror_wheels(wheels)[0].tolist() == [1, 0, 3, 2]


def test_a_wind_turns_the_other_way_and_gusts_are_refused():
    assert mirror_winds(np.array([[5.0, 0.0, 1.5, 0.3]]))[0].tolist() == [5.0, 0.0, 1.5, -0.3]
    with pytest.raises(ValueError, match="gusting"):
        mirror_winds(np.array([[5.0, 1.5, 2.0, 0.3]]))


def test_a_drawn_car_moves_its_mass_and_nozzle_forces_across():
    car = np.arange(CAR_WIDTH, dtype=np.float32)[None]

    mirrored = mirror_cars(car)[0]

    # mass, centre of mass 3, inertia 3, then the 10 forces.
    assert mirrored[:7].tolist() == [0, 1, 2, -3, 4, 5, 6]
    assert mirrored[7:17].tolist() == [8, 7, 10, 9, 13, 14, 11, 12, 16, 15]
    assert mirrored[17:].tolist() == car[0, 17:].tolist()


@pytest.mark.parametrize("mirror", [*WIDTHS, mirror_winds], ids=lambda mirror: mirror.__name__)
def test_rows_of_the_wrong_width_are_refused(mirror):
    with pytest.raises(ValueError, match="shape"):
        mirror(np.zeros((2, 3), np.float32))


def test_the_paired_interval_counts_only_the_pairs_one_side_won():
    cell = PairedCell(
        episodes=100, baseline_wins=60, candidate_wins=70, only_baseline=10, only_candidate=20
    )

    low, high = paired_difference_interval(cell)

    # (20 - 10) / 100 ± 1.96 × √(30 − 10² / 100) / 100
    assert low == pytest.approx(0.1 - 1.96 * 29**0.5 / 100)
    assert high == pytest.approx(0.1 + 1.96 * 29**0.5 / 100)


@pytest.fixture
def mujoco():
    pytest.importorskip("ninelives_mujoco")
    from ninelives import measure_mirror

    return measure_mirror


@pytest.mark.parametrize(("tolerance_m", "above"), [(0.5, True), (2.0, False)])
def test_a_gap_is_above_the_tolerance_only_when_it_is_larger(mujoco, tolerance_m, above):
    one, other = mujoco.Trace(1), mujoco.Trace(1)
    state = np.array([[0, 3, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]], np.float32)
    for trace, height_m in ((one, 3.0), (other, 4.0)):
        state[0, 1] = height_m
        trace.states.append(state.copy())
        trace.airborne.append(np.ones(1, bool))
    tolerance = {name: {"largest": tolerance_m} for name in mujoco.state_distances(state, state)}

    judged = mujoco.judged_gap(one, other, tolerance)["position_m"]

    assert judged["largest"] == 1.0
    assert judged["above_tolerance"] is above
    assert judged["cars_above_tolerance"] == int(above)


def test_the_rules_see_a_mirrored_start_as_the_mirrored_observation(mujoco):
    config = load_sim_config()
    starts = mujoco.drawn_starts(config, 8, 0)

    seen = MujocoEval("off", config, 8, 0, starts=starts).observations()
    mirrored = MujocoEval("off", config, 8, 0, starts=mirror_states(starts)).observations()

    np.testing.assert_allclose(mirrored, mirror_observations(seen), atol=1e-5)


def test_mirrored_cars_fly_as_mirror_images_with_fixed_throttles(mujoco):
    config = load_sim_config()
    fixed = mujoco.FixedThrottles.draw(config, mujoco.drawn_starts(config, 8, 0), 0)

    gaps = mujoco.largest_per_car(fixed.fly(), fixed.mirrored().fly(), mirrored=True)

    for name, values in gaps.items():
        assert values.max() < 1e-4, name


def test_the_report_holds_the_tolerance_the_gaps_and_the_landing_rates(mujoco):
    report = mujoco.measure(pairs=4, first_seed=0)

    quantities = {"position_m", "angle_rad", "speed_m_s", "spin_rad_s"}
    for case in ("fixed_throttles", "pd"):
        assert set(report["tolerance"][case]) == set(report["gap"][case]) == quantities
    # Far above what PD's pairs show (under 1e-5) and far below the step-size tolerance.
    for name, gap in report["gap"]["pd"].items():
        assert gap["largest"] < 1e-4, name
    for controller in ("pd", "ai"):
        rates = report["landing"][controller]
        assert rates["original"]["successes"] - rates["mirrored"]["successes"] == (
            rates["only_original"] - rates["only_mirrored"]
        )
        assert len(rates["paired_95"]) == 2
    assert report["mujoco_version"] and report["policy_hash"]


def test_tolerance_only_flies_no_pairs(mujoco):
    report = mujoco.measure(pairs=2, first_seed=0, tolerance_only=True)

    assert "tolerance" in report
    assert "gap" not in report
    assert "landing" not in report


@pytest.mark.parametrize(
    ("starts", "message"),
    [
        (np.zeros((1, 13), np.float32), "unit quaternion"),
        (np.zeros((2, 13), np.float32), "shape"),
        (np.array([[np.nan, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]], np.float32), "NaN"),
    ],
    ids=["no_rotation", "wrong_shape", "not_a_number"],
)
def test_bad_starts_are_refused(starts, message):
    with pytest.raises(ValueError, match=message):
        MujocoEval("off", load_sim_config(), 1, 0, starts=starts)


def test_starts_are_refused_on_a_course():
    starts = np.array([[0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]], np.float32)

    with pytest.raises(ValueError, match="flat ground"):
        MujocoEval("off", load_sim_config(stage="F"), 1, 0, starts=starts)


def test_a_batch_refuses_no_mujoco_step_in_a_tick(mujoco):
    with pytest.raises(ValueError, match="mujoco_steps_per_tick"):
        mujoco.MujocoCars(1, load_sim_config(), threads=1, mujoco_steps_per_tick=0)

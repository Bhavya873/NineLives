//! Sign tests for what a controller sees (SPEC §4 frames, §9.2): gravity and spin in the
//! body frame, the height ray, and the car model.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

mod common;

use common::{LEVEL, RIGHT_SIDE_DOWN, arcade, new_world, new_world_in, realistic, run_and_collect};
use nl_rules::car_state::CarModel;
use nl_rules::car_state::MAX_HEIGHT_M;
use nl_rules::conventions::DEFAULT_GROUND_FRICTION;
use nl_rules::randomization::sample_variation;
use nl_rules::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};
use nl_sim::world::World;

fn assert_close(actual: [f32; 3], expected: [f32; 3]) {
    for axis in 0..3 {
        assert!(
            (actual[axis] - expected[axis]).abs() < 1e-4,
            "{actual:?} vs {expected:?}"
        );
    }
}

#[test]
fn a_level_car_feels_gravity_straight_down_its_own_minus_y() {
    let world = new_world();

    let state = world.car_state();

    assert_close(state.gravity_dir_body, [0.0, -1.0, 0.0]);
    assert!((state.up_alignment() - 1.0).abs() < 1e-4);
}

#[test]
fn rolling_plus_90_degrees_about_forward_puts_gravity_on_the_right_plus_z() {
    let mut world = new_world();
    world
        .place_car([0.0, 10.0, 0.0], RIGHT_SIDE_DOWN, [0.0; 3], [0.0; 3])
        .unwrap();

    let state = world.car_state();

    assert_close(state.gravity_dir_body, [0.0, 0.0, 1.0]);
    assert!(state.up_alignment().abs() < 1e-4);
}

#[test]
fn spinning_about_world_up_on_a_rolled_car_shows_as_minus_body_z() {
    let mut world = new_world();
    // Rolled right side down, the body's -Z axis points up, so a world-up spin is a
    // spin about body -Z (pitch) in SPEC §4 signs.
    world
        .place_car([0.0, 10.0, 0.0], RIGHT_SIDE_DOWN, [0.0; 3], [0.0, 2.0, 0.0])
        .unwrap();

    let state = world.car_state();

    assert_close(state.angular_velocity_body_rad_s, [0.0, 0.0, -2.0]);
}

#[test]
fn the_height_ray_measures_down_to_the_ground_and_is_capped() {
    let mut world = new_world();
    world
        .place_car([0.0, 5.0, 0.0], LEVEL, [0.0; 3], [0.0; 3])
        .unwrap();
    assert!((world.car_state().height_m - 5.0).abs() < 1e-3);

    world
        .place_car([0.0, 80.0, 0.0], LEVEL, [0.0; 3], [0.0; 3])
        .unwrap();

    assert_eq!(world.car_state().height_m, MAX_HEIGHT_M);
}

#[test]
fn a_settled_car_has_all_wheels_down_and_arcade_doubles_thrust() {
    let mut world = new_world_in(arcade());
    run_and_collect(&mut world, 1.5);

    let state = world.car_state();

    assert_eq!(state.wheels_down(), 4);
    assert!(state.on_wheels());
    assert_eq!(state.mode_thrust_scale, 2.0);
    assert_eq!(state.tank_gate, 1.0);
}

#[test]
fn the_car_model_has_positive_mass_and_inertia_and_lift_pushes_up() {
    let world = new_world();

    let model = world.car_model();

    assert!(model.mass_kg > 1000.0, "{}", model.mass_kg);
    assert!(
        model
            .principal_inertia_kg_m2
            .iter()
            .all(|moment| *moment > 0.0)
    );
    // L_FL (nozzle 0) is a lift nozzle: it pushes straight up the body's +Y.
    let lift = model.nozzle_wrenches[0];
    assert!(
        lift[1] > 0.0 && lift[0] == 0.0 && lift[2] == 0.0,
        "{lift:?}"
    );
}

#[test]
fn a_falling_car_reports_its_fall_speed_in_any_attitude() {
    let mut world = new_world();
    world
        .place_car(
            [0.0, 10.0, 0.0],
            RIGHT_SIDE_DOWN,
            [0.0, -6.0, 0.0],
            [0.0; 3],
        )
        .unwrap();

    let state = world.car_state();

    assert!((state.falling_speed_m_s() - 6.0).abs() < 1e-4);
    assert_close(state.linear_velocity_body_m_s, [0.0, 0.0, 6.0]);
}

#[test]
fn the_car_model_lists_inertia_in_body_axis_order_roll_yaw_pitch() {
    // vehicle.toml gives roll (x), yaw (y), pitch (z); Rapier keeps its own principal-axis
    // order, which once swapped yaw and pitch here (docs/control-upgrade-audit.md, 8).
    let expected = common::vehicle().chassis.inertia_kg_m2;

    let model = new_world().car_model();

    for (axis, (got, want)) in model
        .principal_inertia_kg_m2
        .iter()
        .zip(expected)
        .enumerate()
    {
        assert!(
            (got - want).abs() < 1e-2 * want,
            "axis {axis}: {got} vs {want}"
        );
    }
}

#[test]
fn nozzle_torques_are_about_the_true_centre_of_mass() {
    // L_FL sits at x = 1.6 m and pushes up: its pitch torque (+Z) is lever x × force.
    let mut config = common::vehicle();
    config.chassis.center_of_mass_offset_m = [0.1, 0.0, 0.0];
    let world = nl_sim::world::World::new_on_flat_ground(
        &config,
        common::realistic(),
        nl_rules::conventions::DEFAULT_GROUND_FRICTION,
        0,
    );
    let nozzle = &config.thrusters.nozzles[0];
    let lever_x_m = nozzle.position_m[0] - 0.1;

    let pitch_torque_n_m = world.car_model().nozzle_wrenches[0][5];

    let expected_n_m = lever_x_m * nozzle.max_force_n;
    assert!(
        (pitch_torque_n_m - expected_n_m).abs() < 1.0,
        "{pitch_torque_n_m} vs {expected_n_m}"
    );
}

/// The mass, moments and wrenches of `model` as bits, so that -0.0 and one last-place
/// difference count.
fn bits(model: &CarModel) -> (u32, [u32; 3], Vec<u32>, u32) {
    (
        model.mass_kg.to_bits(),
        model.principal_inertia_kg_m2.map(f32::to_bits),
        model
            .nozzle_wrenches
            .iter()
            .flatten()
            .map(|value| value.to_bits())
            .collect(),
        model.exhaust_speed_m_s.to_bits(),
    )
}

/// PD reads `CarModel::from_config`; before the split it read a throwaway world's.
fn assert_config_model_matches_the_world(vehicle: &VehicleConfig, what: &str) {
    let world = World::new_on_flat_ground(vehicle, realistic(), DEFAULT_GROUND_FRICTION, 0);

    assert_eq!(
        bits(&CarModel::from_config(vehicle)),
        bits(&world.car_model()),
        "{what}"
    );
}

#[test]
fn the_config_gives_pd_the_current_cars_numbers_bit_for_bit() {
    let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap();

    assert_config_model_matches_the_world(&vehicle, "configs/vehicle.toml");
}

#[test]
fn the_config_gives_pd_the_reported_cars_numbers_bit_for_bit() {
    let text = include_str!("../../../configs/vehicle_reported.toml");
    let vehicle = VehicleConfig::from_toml_str(text).unwrap();

    assert_config_model_matches_the_world(&vehicle, "configs/vehicle_reported.toml");
}

#[test]
fn cars_with_other_masses_and_off_centre_mass_match_bit_for_bit() {
    let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap();
    let mut scenarios = ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML).unwrap();
    scenarios.randomization.vary.center_of_mass = true;
    scenarios.randomization.vary.mass = true;
    scenarios.randomization.vary.inertia = true;

    for seed in 0..500 {
        let variation = sample_variation(&scenarios.randomization, &vehicle, realistic(), seed);

        assert_config_model_matches_the_world(&variation.vehicle, &format!("seed {seed}"));
    }
}

//! Domain randomization tests (SPEC §9.8): draws repeat for a seed and stay inside their
//! ranges, latency delays the valves by whole control steps, observation noise has the
//! configured size, and a bad range is refused by name.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

mod common;

use common::{realistic, scenarios, vehicle};
use nl_sim::car_state::CarState;
use nl_sim::episode::Episode;
use nl_sim::obs::{OBS_SPEC, PREV_ACTION_INDEX};
use nl_sim::randomization::{
    CarChange, CarChangeError, EpisodeVariation, ObsNoise, RandomizationConfig, VaryParts,
    add_state_noise, noise_rng, sample_variation,
};
use nl_sim::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig, Stage};

#[test]
fn the_same_seed_gives_the_same_variation_and_another_seed_does_not() {
    let config = scenarios().randomization;

    let first = sample_variation(&config, &vehicle(), realistic(), 9);
    let second = sample_variation(&config, &vehicle(), realistic(), 9);
    let other = sample_variation(&config, &vehicle(), realistic(), 10);

    assert_eq!(first, second);
    assert_ne!(first, other);
}

#[test]
fn every_draw_stays_inside_its_range() {
    let config = scenarios().randomization;
    let base = vehicle();
    for seed in 0..200 {
        let variation = sample_variation(&config, &base, realistic(), seed);
        let mass_ratio = variation.vehicle.chassis.dry_mass_kg / base.chassis.dry_mass_kg;
        assert!((0.9..=1.1).contains(&mass_ratio));
        for axis in variation.vehicle.chassis.center_of_mass_offset_m {
            assert!(axis.abs() <= config.center_of_mass_offset_m);
        }
        let mut nozzles = variation.vehicle.thrusters.nozzles.clone();
        if let Some(stuck) = &variation.stuck_nozzle {
            nozzles[stuck.index] = stuck.healthy.clone();
        }
        let grip_ratio = variation.vehicle.wheels.friction_slip / base.wheels.friction_slip;
        assert!((0.6..=1.2).contains(&grip_ratio));
        for (varied, original) in nozzles.iter().zip(&base.thrusters.nozzles) {
            assert!((0.85..=1.15).contains(&(varied.max_force_n / original.max_force_n)));
        }
        assert!((0.0..=1.0).contains(&variation.wind.strength));
        assert!((0.0..=std::f32::consts::TAU).contains(&variation.wind.direction_yaw_rad));
        assert!((1.0..=2.0).contains(&variation.mode.thrust_scale));
        assert!((150.0..=350.0).contains(&variation.mode.tank_capacity_kg));
        assert!(variation.latency_control_steps <= 2);
        assert!((0.6..=1.2).contains(&variation.ground_friction));
    }
}

#[test]
fn about_forty_percent_of_episodes_get_unlimited_air() {
    let config = scenarios().randomization;

    let unlimited = (0..1000)
        .filter(|seed| {
            sample_variation(&config, &vehicle(), realistic(), *seed)
                .mode
                .unlimited_air
        })
        .count();

    assert!((330..=470).contains(&unlimited), "{unlimited} of 1000");
}

#[test]
fn a_two_step_latency_reaches_the_valves_two_control_steps_late() {
    let mut variation = EpisodeVariation::none(&vehicle(), realistic());
    variation.latency_control_steps = 2;
    let mut episode = Episode::start(&variation, &scenarios(), Stage::A, 4).unwrap();

    let mut valves = Vec::new();
    for _ in 0..3 {
        // One control step is two physics steps (SPEC §7.1).
        episode.step([1.0; 10]);
        episode.step([1.0; 10]);
        valves.push(episode.world().controller_throttles()[0]);
    }

    assert_eq!(valves, [0.0, 0.0, 1.0]);
}

#[test]
fn prev_action_shows_what_the_controller_asked_for_even_under_latency() {
    let mut variation = EpisodeVariation::none(&vehicle(), realistic());
    variation.latency_control_steps = 2;
    let mut episode = Episode::start(&variation, &scenarios(), Stage::A, 4).unwrap();
    let mut throttles = [0.0; 10];
    throttles[4] = 0.7;

    episode.step(throttles);
    let observation = episode.observe();

    assert_eq!(observation[PREV_ACTION_INDEX + 4], 0.7);
    assert_eq!(episode.world().controller_throttles()[4], 0.0);
}

#[test]
fn prev_action_row_is_where_the_observation_says() {
    assert_eq!(OBS_SPEC[PREV_ACTION_INDEX].name, "prev_action.l_fl");
}

#[test]
fn zero_noise_changes_nothing_and_noise_has_about_its_set_size() {
    let mut rng = noise_rng(1);
    let mut state = CarState::default();
    add_state_noise(&mut state, &ObsNoise::default(), &mut rng);
    assert_eq!(state, CarState::default());

    let noise = ObsNoise {
        spin_rad_s: 0.5,
        ..ObsNoise::default()
    };
    let mut sum_of_squares = 0.0;
    for _ in 0..4000 {
        let mut state = CarState::default();
        add_state_noise(&mut state, &noise, &mut rng);
        let spin_x = state.angular_velocity_body_rad_s[0];
        sum_of_squares += spin_x * spin_x;
        assert_eq!(state.gravity_dir_body, CarState::default().gravity_dir_body);
    }
    let std = (sum_of_squares / 4000.0_f32).sqrt();
    assert!((0.45..=0.55).contains(&std), "spin noise std {std}");
}

#[test]
fn a_thrust_scale_range_the_observation_cannot_show_is_refused() {
    let text =
        DEFAULT_SCENARIOS_TOML.replace("thrust_scale = [1.0, 2.0]", "thrust_scale = [1.0, 4.0]");

    let error = ScenariosConfig::from_toml_str(&text).unwrap_err();

    assert!(error.to_string().contains("thrust_scale"), "{error}");
}

#[test]
fn a_bad_randomization_range_is_refused_by_name() {
    let text = DEFAULT_SCENARIOS_TOML.replace(
        "unlimited_air_probability = 0.4",
        "unlimited_air_probability = 1.5",
    );

    let error = ScenariosConfig::from_toml_str(&text).unwrap_err();

    assert!(
        error.to_string().contains("unlimited_air_probability"),
        "{error}"
    );
}

#[test]
fn keeping_the_mode_keeps_the_preset_and_draws_everything_else_the_same() {
    let varying = scenarios().randomization;
    let keeping = RandomizationConfig {
        vary_mode: false,
        ..varying
    };

    let varied = sample_variation(&varying, &vehicle(), realistic(), 9);
    let kept = sample_variation(&keeping, &vehicle(), realistic(), 9);

    assert_eq!(kept.mode, realistic());
    assert_ne!(varied.mode, realistic());
    assert_eq!(kept.vehicle, varied.vehicle);
    assert_eq!(kept.ground_friction, varied.ground_friction);
    assert_eq!(kept.wind, varied.wind);
}

#[test]
fn the_draws_older_results_were_made_with_have_not_moved() {
    let config = RandomizationConfig {
        stuck_nozzle_probability: 0.0,
        ..scenarios().randomization
    };

    let drawn = sample_variation(&config, &vehicle(), realistic(), 9);

    let chassis = &drawn.vehicle.chassis;
    assert_eq!(chassis.dry_mass_kg, 1876.9377);
    assert_eq!(chassis.inertia_kg_m2, [850.43634, 3251.6682, 2901.4885]);
    assert_eq!(
        chassis.center_of_mass_offset_m,
        [0.06577688, -0.036605023, 0.09354282]
    );
    let forces: Vec<f32> = drawn
        .vehicle
        .thrusters
        .nozzles
        .iter()
        .map(|nozzle| nozzle.max_force_n)
        .collect();
    assert_eq!(
        forces,
        [
            11824.169, 12480.2, 10227.512, 12839.484, 4439.779, 3698.1135, 4346.748, 3664.922,
            7347.517, 8372.433,
        ]
    );
    assert_eq!(drawn.vehicle.thrusters.valve_time_constant_s, 0.0343145);
    assert_eq!(drawn.mode.thrust_scale, 1.6323102);
    assert!(drawn.mode.unlimited_air);
    assert_eq!(drawn.mode.tank_capacity_kg, 208.11221);
    assert_eq!(drawn.ground_friction, 0.7659579);
    assert_eq!(drawn.latency_control_steps, 1);
    assert_eq!(drawn.wind.strength, 0.17434466);
    assert_eq!(drawn.wind.direction_yaw_rad, 0.044012066);
}

/// The repo's scenarios with one line of the text changed.
fn randomization_with(from: &str, to: &str) -> RandomizationConfig {
    assert!(DEFAULT_SCENARIOS_TOML.contains(from), "no line {from}");
    let text = DEFAULT_SCENARIOS_TOML.replacen(from, to, 1);
    ScenariosConfig::from_toml_str(&text).unwrap().randomization
}

#[test]
fn every_range_is_read_from_the_config() {
    let base = vehicle();
    let draw = |from: &str, to: &str| {
        sample_variation(&randomization_with(from, to), &base, realistic(), 9)
    };
    let close = |value: f32, wanted: f32| assert!((value - wanted).abs() < 1e-3, "{value}");

    let heavy = draw("mass_factor = [0.9, 1.1]", "mass_factor = [2.0, 2.0]");
    close(
        heavy.vehicle.chassis.dry_mass_kg,
        2.0 * base.chassis.dry_mass_kg,
    );
    let spread = draw(
        "center_of_mass_offset_m = 0.1",
        "center_of_mass_offset_m = 0.0",
    );
    assert_eq!(spread.vehicle.chassis.center_of_mass_offset_m, [0.0; 3]);
    let stiff = draw("inertia_factor = [0.9, 1.1]", "inertia_factor = [2.0, 2.0]");
    close(
        stiff.vehicle.chassis.inertia_kg_m2[0],
        2.0 * base.chassis.inertia_kg_m2[0],
    );
    let strong = draw(
        "max_force_factor = [0.85, 1.15]",
        "max_force_factor = [2.0, 2.0]",
    );
    close(
        strong.vehicle.thrusters.nozzles[9].max_force_n,
        2.0 * base.thrusters.nozzles[9].max_force_n,
    );
    let slow = draw(
        "valve_time_constant_s = [0.02, 0.06]",
        "valve_time_constant_s = [0.5, 0.5]",
    );
    close(slow.vehicle.thrusters.valve_time_constant_s, 0.5);
    let late = draw(
        "latency_control_steps = [0, 2]",
        "latency_control_steps = [5, 5]",
    );
    assert_eq!(late.latency_control_steps, 5);
    let icy = draw(
        "ground_friction = [0.6, 1.2]",
        "ground_friction = [0.1, 0.1]",
    );
    close(icy.ground_friction, 0.1);
    let grippy = draw(
        "tyre_grip_factor = [0.6, 1.2]",
        "tyre_grip_factor = [3.0, 3.0]",
    );
    close(
        grippy.vehicle.wheels.friction_slip,
        3.0 * base.wheels.friction_slip,
    );
    let boosted = draw("thrust_scale = [1.0, 2.0]", "thrust_scale = [2.5, 2.5]");
    close(boosted.mode.thrust_scale, 2.5);
    let tanked = draw(
        "tank_capacity_kg = [150.0, 350.0]",
        "tank_capacity_kg = [9.0, 9.0]",
    );
    close(tanked.mode.tank_capacity_kg, 9.0);
    let endless = draw(
        "unlimited_air_probability = 0.4",
        "unlimited_air_probability = 1.0",
    );
    assert!(endless.mode.unlimited_air);
    let noisy = draw("spin_rad_s = 0.05", "spin_rad_s = 0.7");
    assert_eq!(noisy.obs_noise.spin_rad_s, 0.7);
}

#[test]
fn a_nozzle_sticks_about_as_often_as_set_and_any_of_the_ten_can() {
    let config = RandomizationConfig {
        stuck_nozzle_probability: 0.5,
        ..scenarios().randomization
    };
    let mut stuck_at = [0_u32; 10];
    for seed in 0..2000 {
        let drawn = sample_variation(&config, &vehicle(), realistic(), seed);
        let shut = drawn
            .vehicle
            .thrusters
            .nozzles
            .iter()
            .filter(|nozzle| nozzle.max_force_n == 0.0)
            .count();
        let Some(stuck) = drawn.stuck_nozzle else {
            assert_eq!(shut, 0);
            continue;
        };
        assert_eq!(shut, 1);
        assert_eq!(
            drawn.vehicle.thrusters.nozzles[stuck.index].max_force_n,
            0.0
        );
        assert!(stuck.healthy.max_force_n > 0.0);
        stuck_at[stuck.index] += 1;
    }

    let total: u32 = stuck_at.iter().sum();
    assert!((900..=1100).contains(&total), "{total} of 2000");
    assert!(stuck_at.iter().all(|&count| count > 50), "{stuck_at:?}");
}

#[test]
fn switching_a_part_off_keeps_its_plain_value_and_moves_no_other_draw() {
    let all = RandomizationConfig {
        stuck_nozzle_probability: 1.0,
        ..scenarios().randomization
    };
    let plain = EpisodeVariation::none(&vehicle(), realistic());
    let full = sample_variation(&all, &vehicle(), realistic(), 9);
    type Switch = fn(&mut VaryParts);
    type Restore = fn(&mut EpisodeVariation, &EpisodeVariation);
    let parts: [(&str, Switch, Restore); 10] = [
        (
            "mass",
            |v| v.mass = false,
            |to, plain| {
                to.vehicle.chassis.dry_mass_kg = plain.vehicle.chassis.dry_mass_kg;
            },
        ),
        (
            "center_of_mass",
            |v| v.center_of_mass = false,
            |to, plain| {
                to.vehicle.chassis.center_of_mass_offset_m =
                    plain.vehicle.chassis.center_of_mass_offset_m;
            },
        ),
        (
            "inertia",
            |v| v.inertia = false,
            |to, plain| {
                to.vehicle.chassis.inertia_kg_m2 = plain.vehicle.chassis.inertia_kg_m2;
            },
        ),
        (
            "nozzle_force",
            |v| v.nozzle_force = false,
            |to, plain| {
                let stuck = to.stuck_nozzle.as_mut().unwrap();
                stuck.healthy = plain.vehicle.thrusters.nozzles[stuck.index].clone();
                let index = stuck.index;
                to.vehicle.thrusters.nozzles = plain.vehicle.thrusters.nozzles.clone();
                to.vehicle.thrusters.nozzles[index].max_force_n = 0.0;
            },
        ),
        (
            "valve_lag",
            |v| v.valve_lag = false,
            |to, plain| {
                to.vehicle.thrusters.valve_time_constant_s =
                    plain.vehicle.thrusters.valve_time_constant_s;
            },
        ),
        (
            "control_delay",
            |v| v.control_delay = false,
            |to, plain| {
                to.latency_control_steps = plain.latency_control_steps;
            },
        ),
        (
            "ground_friction",
            |v| v.ground_friction = false,
            |to, plain| {
                to.ground_friction = plain.ground_friction;
            },
        ),
        (
            "sensor_noise",
            |v| v.sensor_noise = false,
            |to, plain| {
                to.obs_noise = plain.obs_noise;
            },
        ),
        (
            "tyre_grip",
            |v| v.tyre_grip = false,
            |to, plain| {
                to.vehicle.wheels.friction_slip = plain.vehicle.wheels.friction_slip;
            },
        ),
        (
            "stuck_nozzle",
            |v| v.stuck_nozzle = false,
            |to, _| {
                let stuck = to.stuck_nozzle.take().unwrap();
                to.vehicle.thrusters.nozzles[stuck.index] = stuck.healthy;
            },
        ),
    ];
    for (name, switch_off, restore) in parts {
        let mut config = all;
        switch_off(&mut config.vary);

        let drawn = sample_variation(&config, &vehicle(), realistic(), 9);

        let mut wanted = full.clone();
        restore(&mut wanted, &plain);
        assert_eq!(drawn, wanted, "{name} off");
        assert_ne!(drawn, full, "{name} off changed nothing");
    }
}

#[test]
fn a_new_range_that_cannot_be_drawn_is_refused_by_name() {
    for (from, to, field) in [
        (
            "tyre_grip_factor = [0.6, 1.2]",
            "tyre_grip_factor = [0.0, 1.2]",
            "tyre_grip_factor",
        ),
        (
            "stuck_nozzle_probability = 0.1",
            "stuck_nozzle_probability = 2.0",
            "stuck_nozzle_probability",
        ),
    ] {
        let text = DEFAULT_SCENARIOS_TOML.replace(from, to);

        let error = ScenariosConfig::from_toml_str(&text).unwrap_err();

        assert!(error.to_string().contains(field), "{error}");
    }
}

#[test]
fn a_fixed_change_changes_only_what_it_names() {
    let plain = EpisodeVariation::none(&vehicle(), realistic());
    let changed = |change| {
        let mut variation = plain.clone();
        variation.apply(change).unwrap();
        variation
    };

    let mut heavy = plain.clone();
    heavy.vehicle.chassis.dry_mass_kg *= 1.5;
    assert_eq!(changed(CarChange::MassFactor(1.5)), heavy);
    let mut slick = plain.clone();
    slick.vehicle.wheels.friction_slip *= 0.5;
    assert_eq!(changed(CarChange::TyreGripFactor(0.5)), slick);
    let mut late = plain.clone();
    late.latency_control_steps = 3;
    assert_eq!(changed(CarChange::DelaySteps(3)), late);
    let stuck = changed(CarChange::StuckNozzle(4));
    assert_eq!(stuck.vehicle.thrusters.nozzles[4].max_force_n, 0.0);
    assert_eq!(stuck.stuck_nozzle.unwrap().index, 4);
}

#[test]
fn a_fixed_change_that_makes_no_car_is_refused() {
    let mut variation = EpisodeVariation::none(&vehicle(), realistic());

    assert_eq!(
        variation.apply(CarChange::MassFactor(0.0)),
        Err(CarChangeError::BadFactor(0.0))
    );
    assert!(
        variation
            .apply(CarChange::TyreGripFactor(f32::NAN))
            .is_err()
    );
    assert_eq!(
        variation.apply(CarChange::DelaySteps(61)),
        Err(CarChangeError::DelayTooLong(61))
    );
    assert_eq!(
        variation.apply(CarChange::StuckNozzle(10)),
        Err(CarChangeError::NoSuchNozzle(10))
    );
    assert_eq!(variation, EpisodeVariation::none(&vehicle(), realistic()));
}

#[test]
fn taking_the_wind_away_moves_no_other_draw() {
    let windy = scenarios().randomization;

    let drawn = sample_variation(&windy.without_wind(), &vehicle(), realistic(), 9);

    let mut wanted = sample_variation(&windy, &vehicle(), realistic(), 9);
    assert!(wanted.wind.strength > 0.0);
    wanted.wind.strength = 0.0;
    assert_eq!(drawn, wanted);
}

//! The external-engine path (`world::external`) against the Rapier path: given the same
//! car state each physics step, both must produce bit-identical observations, rewards
//! and end flags.

use super::*;
use crate::episode::course_for_stage;
use nl_rules::contacts::{BodyPose, MotionBeforeStep, ScrapeRule, sampled_body_contacts};
use nl_rules::conventions::DEFAULT_GROUND_FRICTION;
use nl_rules::conventions::{PHYSICS_HZ, WHEEL_COUNT};
use nl_rules::course::PieceSpec;
use nl_rules::external::{
    COMMAND_FIELDS, COMMAND_LEN, ContactPoint, MAX_BODY_CONTACTS, PhysicsCommand, PhysicsSample,
    Push, ROW_FIELDS, ROW_LEN, SampleError,
};
use nl_rules::input::InputFrame;
use nl_rules::modes::ModesConfig;
use rapier3d::prelude::{Rotation, Vector};

const SEEDS: u64 = 300;

fn config() -> TrainingConfig {
    let text = |name: &str| {
        let path = format!("{}/../../configs/{name}", env!("CARGO_MANIFEST_DIR"));
        std::fs::read_to_string(path).expect("config file")
    };
    TrainingConfig {
        vehicle: VehicleConfig::from_toml_str(&text("vehicle.toml")).expect("vehicle"),
        mode: ModesConfig::from_toml_str(&text("modes.toml"))
            .expect("modes")
            .realistic,
        scenarios: ScenariosConfig::from_toml_str(&text("scenarios.toml")).expect("scenarios"),
        reward: RewardConfig::from_toml_str(&text("reward.toml")).expect("reward"),
        randomize: false,
        randomize_share: 1.0,
    }
}

/// Throttles that differ by seed: nothing, everything, or a changing pattern.
fn throttles(seed: u64, control_step: u32) -> [f32; NOZZLE_COUNT] {
    match seed % 3 {
        0 => [0.0; NOZZLE_COUNT],
        1 => std::array::from_fn(|i| {
            f32::from((seed + i as u64 + u64::from(control_step / 20)) % 4 == 0)
        }),
        _ => [0.3; NOZZLE_COUNT],
    }
}

fn bits(outcome: &StepOutcome) -> (Vec<u32>, Vec<u32>, bool, bool) {
    (
        outcome.observation.iter().map(|v| v.to_bits()).collect(),
        outcome
            .terms
            .as_array()
            .iter()
            .map(|v| v.to_bits())
            .collect(),
        outcome.terminated,
        outcome.truncated,
    )
}

/// The sample as a row, each value put where `ROW_FIELDS` says its field is.
fn row_of(sample: &PhysicsSample) -> [f32; ROW_LEN] {
    let flag = |on: bool| if on { 1.0 } else { 0.0 };
    let mut row = [0.0; ROW_LEN];
    let mut put = |name: &str, values: &[f32]| {
        let index = ROW_FIELDS
            .iter()
            .position(|field| field.0 == name)
            .expect("a declared field");
        let start: usize = ROW_FIELDS[..index].iter().map(|field| field.1).sum();
        assert_eq!(values.len(), ROW_FIELDS[index].1, "{name}");
        row[start..start + values.len()].copy_from_slice(values);
    };
    put("position_m", &sample.position_m);
    put("rotation_xyzw", &sample.rotation_xyzw);
    put("linear_velocity_m_s", &sample.linear_velocity_m_s);
    put("angular_velocity_rad_s", &sample.angular_velocity_rad_s);
    put(
        "linear_velocity_before_step_m_s",
        &sample.linear_velocity_before_step_m_s,
    );
    put(
        "angular_velocity_before_step_rad_s",
        &sample.angular_velocity_before_step_rad_s,
    );
    put("wheel_contact", &sample.wheel_contact.map(flag));
    put("suspension_m", &sample.suspension_m);
    put("valve_openings", &sample.valve_openings);
    put("air_kg", &[sample.air_kg]);
    put("air_used_kg", &[sample.air_used_kg]);
    put("tank_idle_s", &[sample.tank_idle_s]);
    put("contact_count", &[sample.contact_count as f32]);
    let contacts: Vec<f32> = sample
        .contacts
        .iter()
        .flat_map(|contact| {
            let [x, y, z] = contact.position_m;
            let [nx, ny, nz] = contact.normal;
            let (roof, solid) = (flag(contact.roof), flag(contact.solid));
            [x, y, z, contact.distance_m, roof, nx, ny, nz, solid]
        })
        .collect();
    put("contacts", &contacts);
    row
}

/// What the flown episodes showed, so the comparison is known to cover them.
#[derive(Default)]
struct Seen {
    saves: u32,
    crashes: u32,
    hard_landings: u32,
    timeouts: u32,
}

/// Flies `seed` in Rapier, feeding each physics step's state, as a row, to a second
/// environment.
fn fly_both(seed: u64, rapier: &mut TrainingEnv, mirror: &mut TrainingEnv, seen: &mut Seen) {
    let first = rapier.reset(seed).expect("reset");
    let mirrored = mirror.reset(seed).expect("reset");
    assert_eq!(first, mirrored);
    let mut control_step = 0;
    loop {
        let throttles = throttles(seed, control_step);
        let start = rapier.begin_control_step().expect("running");
        let mirror_start = mirror.begin_control_step().expect("running");
        loop {
            let commanded = mirror
                .begin_external_step(throttles)
                .expect("the mirror runs as long as Rapier does")
                .throttles;
            let episode = rapier.episode.as_mut().expect("running");
            episode.step(throttles);
            assert_eq!(
                commanded,
                episode.world().commanded_last_step,
                "seed {seed}"
            );
            let row = row_of(&episode.world().physics_sample());
            let sample = PhysicsSample::from_row(&row).expect("row");
            let done = rapier.after_physics_step();
            assert_eq!(mirror.finish_external_step(&sample), done, "seed {seed}");
            if done {
                break;
            }
        }
        let outcome = rapier
            .finish_control_step(start, throttles)
            .expect("outcome");
        let other = mirror
            .finish_control_step(mirror_start, throttles)
            .expect("outcome");
        assert_eq!(
            bits(&outcome),
            bits(&other),
            "seed {seed} step {control_step}"
        );
        assert_eq!(outcome.finished, other.finished, "seed {seed}");
        control_step += 1;
        if let Some(finished) = outcome.finished {
            seen.saves += finished.result.saves;
            seen.crashes += u32::from(finished.result.crash_cause.is_some());
            seen.hard_landings += finished.result.hard_landings;
            seen.timeouts += u32::from(outcome.truncated);
            return;
        }
    }
}

#[test]
fn both_engines_paths_give_identical_observations_and_rewards_from_the_same_state() {
    // Stage C (Hop, car rows) and Stage E (knocks), with fewer seeds: their episodes are
    // long.
    for stage in [Stage::C, Stage::E] {
        let mut rapier = TrainingEnv::new(config(), stage);
        let mut mirror = TrainingEnv::new(config(), stage);
        for seed in (0..SEEDS / 10).filter(|&seed| !has_a_kick_plate(stage, seed)) {
            fly_both(seed, &mut rapier, &mut mirror, &mut Seen::default());
        }
    }

    let mut rapier = TrainingEnv::new(config(), Stage::A);
    let mut mirror = TrainingEnv::new(config(), Stage::A);
    let mut seen = Seen::default();

    for seed in 0..SEEDS {
        fly_both(seed, &mut rapier, &mut mirror, &mut seen);
    }
    // Episodes that run out of time: too short to land and hold.
    let mut short = config();
    short.scenarios.episode.time_limit_s = 0.5;
    let mut rapier = TrainingEnv::new(short.clone(), Stage::A);
    let mut mirror = TrainingEnv::new(short, Stage::A);
    fly_both(0, &mut rapier, &mut mirror, &mut seen);

    assert!(seen.saves > 0, "no save was compared");
    assert!(seen.crashes > 0, "no crash was compared");
    assert!(seen.hard_landings > 0, "no hard landing was compared");
    assert!(seen.timeouts > 0, "no time limit was compared");
}

#[test]
fn a_row_is_read_field_by_field() {
    // Every number is its own index, except the flags and the contact count.
    let mut row: [f32; ROW_LEN] = std::array::from_fn(|index| index as f32);
    row[19..23].copy_from_slice(&[1.0, 0.0, 0.0, 1.0]);
    row[40] = 2.0;
    for contact in 0..MAX_BODY_CONTACTS {
        row[45 + 9 * contact] = f32::from(contact == 1);
        row[49 + 9 * contact] = f32::from(contact == 2);
    }

    let sample = PhysicsSample::from_row(&row).expect("row");

    let expected = PhysicsSample {
        position_m: [0.0, 1.0, 2.0],
        rotation_xyzw: [3.0, 4.0, 5.0, 6.0],
        linear_velocity_m_s: [7.0, 8.0, 9.0],
        angular_velocity_rad_s: [10.0, 11.0, 12.0],
        linear_velocity_before_step_m_s: [13.0, 14.0, 15.0],
        angular_velocity_before_step_rad_s: [16.0, 17.0, 18.0],
        wheel_contact: [true, false, false, true],
        suspension_m: [23.0, 24.0, 25.0, 26.0],
        valve_openings: std::array::from_fn(|nozzle| (27 + nozzle) as f32),
        air_kg: 37.0,
        air_used_kg: 38.0,
        tank_idle_s: 39.0,
        contact_count: 2,
        contacts: std::array::from_fn(|contact| {
            let start = (41 + 9 * contact) as f32;
            ContactPoint {
                position_m: [start, start + 1.0, start + 2.0],
                distance_m: start + 3.0,
                roof: contact == 1,
                normal: [start + 5.0, start + 6.0, start + 7.0],
                solid: contact == 2,
            }
        }),
    };
    assert_eq!(sample, expected);
}

#[test]
fn a_bad_row_is_refused() {
    let mut row = [0.0; ROW_LEN];
    assert_eq!(
        PhysicsSample::from_row(&row[1..]),
        Err(SampleError::WrongLength(ROW_LEN - 1))
    );

    row[2] = f32::NAN;
    assert_eq!(
        PhysicsSample::from_row(&row),
        Err(SampleError::NotFinite(2))
    );

    row[2] = 0.0;
    row[40] = 33.0;
    assert_eq!(
        PhysicsSample::from_row(&row),
        Err(SampleError::BadContactCount)
    );
}

/// A Stage D car, which starts on its wheels, moved by hand-made physics states: each
/// entry of `steps` is (wheels down, fall speed in m/s, spin in rad/s, physics steps).
fn driven_car_after(steps: &[(bool, f32, f32, u32)]) -> EpisodeResult {
    car_after(Stage::D, steps, None)
}

/// A `stage` car moved by the hand-made states of `driven_car_after`, held level, its
/// body resting on the ground during the step of `steps` at index `touching`.
fn car_after(
    stage: Stage,
    steps: &[(bool, f32, f32, u32)],
    touching: Option<usize>,
) -> EpisodeResult {
    let config = config();
    let variation = EpisodeVariation::none(&config.vehicle, config.mode);
    let start_episode = || Episode::start(&variation, &config.scenarios, stage, 0).expect("start");
    // A sample can only be read from a world that has stepped.
    let mut stepped = start_episode();
    stepped.step([0.0; NOZZLE_COUNT]);
    let start = stepped.world().physics_sample();
    let mut episode = start_episode();
    for (index, &(wheels_down, fall_m_s, spin_rad_s, count)) in steps.iter().enumerate() {
        let mut sample = PhysicsSample {
            rotation_xyzw: [0.0, 0.0, 0.0, 1.0],
            linear_velocity_m_s: [0.0, -fall_m_s, 0.0],
            angular_velocity_rad_s: [0.0, spin_rad_s, 0.0],
            wheel_contact: [wheels_down; WHEEL_COUNT],
            contact_count: 0,
            ..start
        };
        if touching == Some(index) {
            let [x, y, z] = sample.position_m;
            sample.contact_count = 1;
            sample.contacts[0] = ContactPoint {
                position_m: [x, y - 0.45, z],
                normal: [0.0, -1.0, 0.0],
                ..ContactPoint::default()
            };
        }
        for _ in 0..count {
            episode
                .begin_external_step([0.0; NOZZLE_COUNT])
                .expect("still running");
            episode.finish_external_step(&sample);
        }
    }
    episode.result()
}

#[test]
fn a_driven_cars_landing_is_the_contact_that_ends_its_first_real_flight() {
    let on_wheels = (true, 0.0, 0.0, 10);

    let result = driven_car_after(&[
        on_wheels,
        // A 0.1 s rebound, too short to be a take-off.
        (false, 1.0, 1.0, 12),
        on_wheels,
        (false, 4.0, 2.0, 60),
        on_wheels,
        // A second flight does not replace the first landing.
        (false, 6.0, 3.0, 60),
        on_wheels,
    ]);

    assert_eq!(result.touchdown_fall_m_s, Some(4.0));
    assert_eq!(result.touchdown_spin_rad_s, Some(2.0));
}

#[test]
fn a_driven_car_that_never_really_leaves_the_ground_reports_no_landing() {
    let on_wheels = (true, 0.0, 0.0, 10);

    let result = driven_car_after(&[on_wheels, (false, 1.0, 1.0, 12), on_wheels]);

    assert_eq!(result.touchdown_fall_m_s, None);
    assert_eq!(result.touchdown_spin_rad_s, None);
}

#[test]
fn a_run_on_its_wheels_alone_never_touches_with_its_body() {
    let on_wheels = (true, 0.0, 0.0, 10);

    let result = driven_car_after(&[on_wheels, (false, 4.0, 2.0, 60), on_wheels]);

    assert!(!result.body_touched);
}

#[test]
fn a_body_touch_is_remembered_after_it_ends() {
    let on_wheels = (true, 0.0, 0.0, 10);

    let result = car_after(
        Stage::D,
        &[on_wheels, (false, 0.0, 0.0, 1), on_wheels],
        Some(1),
    );

    assert!(result.body_touched);
}

/// A settle time as the whole physics steps it stands for.
fn settle_steps(settle_s: Option<f32>) -> Option<u32> {
    settle_s.map(|settle_s| (settle_s * PHYSICS_HZ as f32).round() as u32)
}

#[test]
fn a_driven_cars_second_settle_time_counts_from_the_landing_after_the_jump() {
    let result = car_after(
        Stage::F,
        &[
            // The drop the car starts with, then the drive.
            (false, 1.0, 0.0, 12),
            (true, 0.0, 0.0, 100),
            // The jump, then a landing that still spins before it settles.
            (false, 4.0, 2.0, 60),
            (true, 0.0, 2.0, 24),
            (true, 0.0, 0.0, 30),
        ],
        None,
    );

    // The drive and the jump are between the first contact and the landing.
    assert_eq!(settle_steps(result.settle_time_s), Some(100 + 60 + 24));
    assert_eq!(settle_steps(result.settle_after_landing_s), Some(24));
}

#[test]
fn both_settle_times_are_the_same_for_a_car_that_starts_in_the_air() {
    let result = car_after(
        Stage::A,
        &[
            (false, 4.0, 1.0, 30),
            (true, 0.0, 2.0, 24),
            (true, 0.0, 0.0, 30),
        ],
        None,
    );

    assert_eq!(settle_steps(result.settle_time_s), Some(24));
    assert_eq!(result.settle_after_landing_s, result.settle_time_s);
}

#[test]
fn both_settle_times_count_from_the_first_contact_for_a_car_that_never_flies() {
    let result = car_after(
        Stage::F,
        &[
            (true, 0.0, 0.0, 10),
            // A 0.1 s rebound, too short to be a take-off.
            (false, 1.0, 1.0, 12),
            (true, 0.0, 2.0, 24),
            (true, 0.0, 0.0, 30),
        ],
        None,
    );

    assert_eq!(result.touchdown_spin_rad_s, None);
    assert_eq!(settle_steps(result.settle_time_s), Some(10 + 12 + 24));
    assert_eq!(result.settle_after_landing_s, result.settle_time_s);
}

#[test]
fn a_car_that_lands_and_never_settles_has_neither_settle_time() {
    let result = car_after(
        Stage::F,
        &[
            (true, 0.0, 0.0, 10),
            (false, 4.0, 2.0, 60),
            (true, 0.0, 2.0, 30),
        ],
        None,
    );

    assert_eq!(result.settle_time_s, None);
    assert_eq!(result.settle_after_landing_s, None);
}

#[test]
fn a_kick_plate_crossed_on_one_step_pushes_once_on_the_next() {
    let config = config();
    let variation = EpisodeVariation::none(&config.vehicle, config.mode);
    let mut episode =
        Episode::start(&variation, &config.scenarios, Stage::F, 3).expect("a Stage F start");
    let mut moving = Episode::start(&variation, &config.scenarios, Stage::F, 3).expect("start");
    moving.step([0.0; NOZZLE_COUNT]);
    let start = moving.world().physics_sample();
    let plate_x_m = config.scenarios.stage_f.plate_ahead_m;
    let at = |x_m: f32| PhysicsSample {
        position_m: [x_m, start.position_m[1], start.position_m[2]],
        wheel_contact: [true; WHEEL_COUNT],
        contact_count: 0,
        ..start
    };
    let mut pushes = Vec::new();

    for x_m in [
        0.0,
        plate_x_m,
        plate_x_m + 0.1,
        plate_x_m + 10.0,
        plate_x_m + 11.0,
    ] {
        let command = episode
            .begin_external_step([0.0; NOZZLE_COUNT])
            .expect("still running");
        pushes.push(command.push);
        episode.finish_external_step(&at(x_m));
    }

    let kicked: Vec<usize> = (0..pushes.len())
        .filter(|step| pushes[*step] != Push::default())
        .collect();
    assert_eq!(kicked, [2], "one push, on the step after the plate");
    assert!(
        pushes[2].impulse_n_s[1] > 0.0,
        "the plate throws the car up"
    );
}

/// `--car reported` with the pressure air model, and shoves on.
fn reported_pressure_config() -> TrainingConfig {
    const MODES: &str = concat!(
        include_str!("../../../configs/modes_reported.toml"),
        "\n",
        include_str!("../../../configs/pressure_air.toml")
    );
    let mut config = config();
    config.vehicle =
        VehicleConfig::from_toml_str(include_str!("../../../configs/vehicle_reported.toml"))
            .expect("vehicle");
    config.mode = ModesConfig::from_toml_str(MODES).expect("modes").realistic;
    let forces = config.scenarios.outside_forces.as_mut().expect("section");
    forces.strength = 1.0;
    forces.wind = false;
    forces.shoves = true;
    config
}

/// A level reported car in the air with `air_kg` in its tank, spinning at `spin_rad_s`
/// about the world's axes, its frame at `position_m` and its velocity zero.
fn spinning(position_m: [f32; 3], spin_rad_s: [f32; 3], air_kg: f32) -> PhysicsSample {
    PhysicsSample {
        position_m,
        rotation_xyzw: [0.0, 0.0, 0.0, 1.0],
        angular_velocity_rad_s: spin_rad_s,
        angular_velocity_before_step_rad_s: spin_rad_s,
        air_kg,
        ..PhysicsSample::default()
    }
}

fn reported_world(air_kg: f32) -> World {
    let config = reported_pressure_config();
    let mut world =
        World::new_on_flat_ground(&config.vehicle, config.mode, DEFAULT_GROUND_FRICTION, 0);
    world.set_air_kg(air_kg);
    world
}

// A point 1 m ahead of the dry car's centre of mass, pitching nose down at 5.9 rad/s, meets
// a surface below at 5.9 m/s about that centre. A full tank moves the centre 38 mm back, so
// the point is 1.038 m ahead of it and arrives at 6.13 m/s: past the 6 m/s crash speed.
#[test]
fn a_spinning_contact_is_judged_about_the_centre_of_mass_with_its_gas() {
    for (air_kg, crashes) in [(250.0, true), (0.0, false)] {
        let mut world = reported_world(air_kg);
        let start = world.chassis_pose().position_m;
        let mut sample = spinning(start, [0.0, 0.0, -5.9], air_kg);
        sample.contact_count = 1;
        sample.contacts[0] = ContactPoint {
            position_m: [start[0] + 1.0, start[1], start[2]],
            normal: [0.0, -1.0, 0.0],
            ..ContactPoint::default()
        };

        world.begin_external_step(InputFrame::default());
        world.finish_external_step(&sample);

        assert_eq!(world.is_crashed(), crashes, "{air_kg} kg");
    }
}

// The seat is at (-0.2, 0.15, -0.35) from the dry centre of mass. Yawing at 5 rad/s it
// feels 25 × (x, z) of its arm on top of gravity: 1.434 g with an empty tank, and 1.402 g
// with a full one, whose centre of mass is 38 mm nearer the seat.
#[test]
fn the_seats_g_load_is_measured_from_the_centre_of_mass_with_its_gas() {
    for (air_kg, seat_g) in [(250.0, 1.4018), (0.0, 1.4336)] {
        let mut world = reported_world(air_kg);
        let sample = spinning([0.0, 20.0, 0.0], [0.0, 5.0, 0.0], air_kg);

        for _ in 0..360 {
            world.begin_external_step(InputFrame::default());
            world.finish_external_step(&sample);
        }

        let found_g = world.g_load();
        assert!((found_g - seat_g).abs() < 1e-3, "{air_kg} kg: {found_g}");
    }
}

/// The first shove of `seed`'s episode with a full tank of `tank_kg`, turned into the
/// car's frame. A Stage A car starts tipped, so a flip shove lands on its first step.
fn first_shove(seed: u64, tank_kg: f32) -> (Vector, Vector) {
    let mut config = reported_pressure_config();
    config.mode.tank_capacity_kg = tank_kg;
    let variation = EpisodeVariation::none(&config.vehicle, config.mode);
    let mut episode = Episode::start(&variation, &config.scenarios, Stage::A, seed).expect("start");
    episode.add_outside_forces(&config.scenarios);
    let sample = spinning([0.0, 50.0, 0.0], [0.0; 3], tank_kg);
    loop {
        let [x, y, z, w] = episode.world().chassis_pose().rotation_xyzw;
        let to_body = Rotation::from_xyzw(x, y, z, w).inverse();
        let command = episode
            .begin_external_step([0.0; NOZZLE_COUNT])
            .expect("the shove comes before the episode ends");
        if command.push != Push::default() {
            let turned = |v| to_body * Vector::from_array(v);
            return (
                turned(command.push.impulse_n_s),
                turned(command.push.angular_n_m_s),
            );
        }
        episode.finish_external_step(&sample);
    }
}

// A full tank's centre of mass is 0.3 × 250 / 1950 m behind a nearly empty one's, so the
// same push at the same point turns the car by that much more arm.
#[test]
fn an_episodes_shove_turns_the_car_about_the_centre_of_mass_with_its_gas() {
    // A tank must hold something; a gram moves the centre by nothing that shows.
    const NEARLY_NONE_KG: f32 = 0.001;
    let shift_m = 0.3 * 250.0 / 1950.0;

    // A shove shrunk to the angular limit is shrunk by another share on each tank.
    let (full, empty) = (0..50)
        .map(|seed| (first_shove(seed, 250.0), first_shove(seed, NEARLY_NONE_KG)))
        .find(|(full, empty)| (full.0 - empty.0).length() < 0.1)
        .expect("a shove under the angular limit");

    let added = Vector::new(shift_m, 0.0, 0.0).cross(empty.0);
    assert!(added.length() > 1.0, "{added}");
    assert!(
        (full.1 - empty.1 - added).length() < 0.05,
        "{full:?} {empty:?}"
    );
}

#[test]
fn a_command_row_is_laid_out_as_its_fields_say() {
    let command = PhysicsCommand {
        throttles: std::array::from_fn(|nozzle| nozzle as f32),
        pedal: 10.0,
        steer: 11.0,
        push: Push {
            impulse_n_s: [12.0, 13.0, 14.0],
            angular_n_m_s: [15.0, 16.0, 17.0],
        },
    };

    let row = command.to_row();

    assert_eq!(row, std::array::from_fn(|index| index as f32));
    let width: usize = COMMAND_FIELDS.iter().map(|field| field.1).sum();
    assert_eq!(width, COMMAND_LEN);
}

#[test]
fn a_sampled_contact_is_judged_along_its_own_normal() {
    let before = MotionBeforeStep {
        linear_velocity_m_s: Vector::new(20.0, -1.0, 0.0),
        angular_velocity_rad_s: Vector::ZERO,
        centre_of_mass_m: Vector::ZERO,
    };
    let rule = ScrapeRule {
        body_half_height_m: 0.45,
        underbody_margin_m: 0.1,
        normal_limit_rad: 0.5,
        max_normal_m_s: 5.0,
        max_tilt_rad: 1.0,
    };
    let body = BodyPose {
        position_m: Vector::ZERO,
        rotation: Rotation::IDENTITY,
        tilt_rad: 0.0,
    };
    let into_a_wall = |normal: [f32; 3]| {
        let point = ContactPoint {
            position_m: [2.0, 0.0, 0.0],
            distance_m: 0.0,
            roof: false,
            normal,
            solid: true,
        };
        sampled_body_contacts(&[point], &before, &rule, &body).impact_speed_m_s
    };

    assert_eq!(into_a_wall([1.0, 0.0, 0.0]), 20.0);
    assert_eq!(into_a_wall([0.0, -1.0, 0.0]), 1.0);
}

/// A kick plate's push is already in the state Rapier's car reached, so the mirror here
/// would take it twice; the kick plate has a test of its own.
fn has_a_kick_plate(stage: Stage, seed: u64) -> bool {
    let variation = EpisodeVariation::none(&config().vehicle, config().mode);
    course_for_stage(&variation, &config().scenarios, stage, seed)
        .expect("course")
        .is_some_and(|course| {
            course
                .pieces
                .iter()
                .any(|piece| matches!(piece, PieceSpec::KickPlate { .. }))
        })
}

/// Arcade, the mode whose Hop is high enough for Stage C to draw car rows.
fn arcade() -> ModeParams {
    ModesConfig::from_toml_str(nl_rules::modes::DEFAULT_MODES_TOML)
        .expect("modes")
        .arcade
}

/// A Stage C seed with a car row, and a point over its first parked car.
fn a_row_and_a_point_over_it(scenarios: &ScenariosConfig) -> (u64, [f32; 3]) {
    let variation = EpisodeVariation::none(&config().vehicle, arcade());
    (0..100)
        .find_map(|seed| {
            let course =
                course_for_stage(&variation, scenarios, Stage::C, seed).expect("course")?;
            course.pieces.iter().find_map(|piece| match piece {
                PieceSpec::CarRow { pos, .. } => Some((seed, [pos[0] + 2.0, 2.0, pos[2]])),
                _ => None,
            })
        })
        .expect("a seed with a row")
}

#[test]
fn over_a_row_a_solid_contact_fails_the_episode_and_the_ground_does_not() {
    let (seed, position_m) = a_row_and_a_point_over_it(&config().scenarios);
    for (solid, status) in [
        (false, EpisodeStatus::Running),
        (true, EpisodeStatus::HitObstacle),
    ] {
        let mut arcade_config = config();
        arcade_config.mode = arcade();
        let mut env = TrainingEnv::new(arcade_config, Stage::C);
        env.reset(seed).expect("reset");
        env.begin_external_step([0.0; NOZZLE_COUNT])
            .expect("running");
        let mut sample = PhysicsSample {
            position_m,
            rotation_xyzw: [0.0, 0.0, 0.0, 1.0],
            air_kg: 260.0,
            contact_count: 1,
            ..PhysicsSample::default()
        };
        sample.contacts[0] = ContactPoint {
            position_m,
            normal: [0.0, -1.0, 0.0],
            solid,
            ..ContactPoint::default()
        };

        env.finish_external_step(&sample);

        assert_eq!(env.episode().expect("episode").status(), status);
    }
}

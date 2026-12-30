//! The external-engine path (`world::external`) against the Rapier path: given the same
//! car state each physics step, both must produce bit-identical observations, rewards
//! and end flags.

use super::*;
use crate::modes::ModesConfig;
use crate::world::external::{PhysicsSample, ROW_LEN, SampleError};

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

/// What the flown episodes showed, so the comparison is known to cover them.
#[derive(Default)]
struct Seen {
    saves: u32,
    crashes: u32,
    hard_landings: u32,
    timeouts: u32,
}

/// Flies `seed` in Rapier, feeding each physics step's state to a second environment.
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
            mirror
                .begin_external_step(throttles)
                .expect("the mirror runs as long as Rapier does");
            let episode = rapier.episode.as_mut().expect("running");
            episode.step(throttles);
            let sample = episode.world().physics_sample();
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
    let mut row = [0.0; ROW_LEN];
    for (index, value) in row.iter_mut().enumerate() {
        *value = index as f32;
    }
    // Position 3, rotation 4, velocities 12, wheels 8, valves 10, tank 3: the count is at 40.
    row[40] = 1.0;

    let sample = PhysicsSample::from_row(&row).expect("row");

    assert_eq!(sample.position_m, [0.0, 1.0, 2.0]);
    assert_eq!(sample.angular_velocity_rad_s, [10.0, 11.0, 12.0]);
    assert_eq!(sample.suspension_m, [23.0, 24.0, 25.0, 26.0]);
    assert_eq!((sample.air_kg, sample.tank_idle_s), (37.0, 39.0));
    assert_eq!(sample.contact_count, 1);
    assert_eq!(sample.contacts[0].position_m, [41.0, 42.0, 43.0]);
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
    row[40] = 17.0;
    assert_eq!(
        PhysicsSample::from_row(&row),
        Err(SampleError::BadContactCount)
    );
}

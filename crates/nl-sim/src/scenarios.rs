//! Starting a Stage A or B episode in the world: the draws are
//! `nl_rules::scenarios`, and the car is placed and settled here.

use rand::SeedableRng;
use rand_chacha::ChaCha8Rng;

use crate::world::World;
use nl_rules::checkpoint::{Checkpoint, PlaceCarError};
use nl_rules::scenarios::{ScenariosConfig, Stage, sample_tip_over, stage_a_start};
use nl_rules::spin_axis::{ScenarioTag, SpinAxis};

/// The ChaCha8 stream scenario draws use (Chaos uses the default stream 0).
const SCENARIO_RNG_STREAM: u64 = 1;
/// Places the car for a new Stage A or B episode drawn from `seed`, with a full tank.
/// The driving stages C, D and E start through `episode::Episode`, which also builds
/// their course and driver bot; for them this only refills the tank.
pub fn start_episode(
    world: &mut World,
    stage: Stage,
    config: &ScenariosConfig,
    seed: u64,
) -> Result<(), PlaceCarError> {
    start_episode_tagged(world, stage, config, false, seed).map(|_| ())
}

/// Like `start_episode`, and says what the start was. With `widened` (and the widening
/// switched on in `config`) a Stage A drop may be a scripted flip or roll entry.
pub(crate) fn start_episode_tagged(
    world: &mut World,
    stage: Stage,
    config: &ScenariosConfig,
    widened: bool,
    seed: u64,
) -> Result<ScenarioTag, PlaceCarError> {
    let mut rng = ChaCha8Rng::seed_from_u64(seed);
    // The world seeds Chaos from the same seed; a stream of its own keeps the start's
    // draws from repeating Chaos's knocks.
    rng.set_stream(SCENARIO_RNG_STREAM);
    let mut tag = ScenarioTag::default();
    let start = match stage {
        Stage::A => {
            let (start, stage_a_tag) = stage_a_start(config, widened, seed, &mut rng);
            tag = stage_a_tag;
            start
        }
        Stage::B => sample_tip_over(&config.stage_b, &mut rng),
        Stage::C | Stage::D | Stage::E | Stage::F | Stage::G => {
            world.refill_tank();
            return Ok(tag);
        }
    };
    place(world, &start, 0.0)?;
    // Raise (Stage B: or lower) the car until its lowest corner sits the clearance
    // above the ground: a tilted car reaches further down than its centre suggests.
    let gap_m = world.lowest_chassis_point_m();
    let clearance_m = config.episode.spawn_clearance_m;
    let lift_m = match stage {
        Stage::B => clearance_m - gap_m,
        _ => (clearance_m - gap_m).max(0.0),
    };
    place(world, &start, lift_m)?;
    world.refill_tank();
    if stage == Stage::A && tag.spin_axis.is_none() {
        // A plain random drop has no preset, only the axis its start spin is mostly about.
        tag.spin_axis = SpinAxis::dominant(world.car_state().angular_velocity_body_rad_s);
    }
    Ok(tag)
}

/// Puts the car at `start`, raised by `lift_m`.
fn place(world: &mut World, start: &Checkpoint, lift_m: f32) -> Result<(), PlaceCarError> {
    let [x, y, z] = start.pose.position_m;
    world.place_car(
        [x, y + lift_m, z],
        start.pose.rotation_xyzw,
        start.linear_velocity_m_s,
        start.angular_velocity_rad_s,
    )
}

//! The golden trace: a fixed, scripted drive used to prove determinism (SPEC §7.10).
//!
//! The same 2000 steps of scripted input are run on every platform. After every step
//! the car's pose and velocities are folded into a 64-bit FNV-1a hash of their exact
//! bits, and at the end the whole world snapshot is folded in too, so any difference
//! anywhere changes the hash. The expected result is stored in
//! `crates/nl-sim/tests/golden/flat_drive.json`, recorded with the frozen car in
//! `tests/golden/vehicle.toml`. `cargo test` checks it natively; M2 adds the same
//! check for the wasm build.

use nl_rules::hash::{FNV_OFFSET_BASIS, fnv1a_add_bytes};
use serde::{Deserialize, Serialize};

use crate::world::{SnapshotError, World};
use nl_rules::conventions::DEFAULT_GROUND_FRICTION;
use nl_rules::conventions::{NOZZLE_COUNT, PHYSICS_HZ};
use nl_rules::input::{BUTTON_BOOST, BUTTON_CHAOS, BUTTON_HOP, InputFrame};
use nl_rules::modes::{ModesConfig, ModesConfigError};
use nl_rules::vehicle_config::{VehicleConfig, VehicleConfigError};

/// Number of physics steps in the golden trace (SPEC §7.10).
pub const GOLDEN_TRACE_STEPS: u32 = 2000;

/// The frozen car the golden hash was recorded with. Tuning `configs/vehicle.toml`
/// must not change the golden hash, so the trace uses this copy instead.
pub const GOLDEN_VEHICLE_TOML: &str = include_str!("../tests/golden/vehicle.toml");

/// The frozen modes the golden hash was recorded with (the trace uses Realistic).
pub const GOLDEN_MODES_TOML: &str = include_str!("../tests/golden/modes.toml");

/// Seed for the world's random generator during the golden trace.
const GOLDEN_TRACE_SEED: u64 = 0;

/// The result of running the golden trace. It is stored as JSON in
/// `tests/golden/flat_drive.json`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GoldenTraceResult {
    /// Steps that were run.
    pub steps: u32,
    /// Hash of every step's pose, velocities and events plus the final snapshot, as 16 hex digits.
    #[serde(rename = "hash")]
    pub hash_hex: String,
    /// Where the car ended up, for a human-readable sanity check.
    pub final_position_m: [f32; 3],
}

/// The scripted driver input for `step`: wait, accelerate, Hop, Boost, turn left,
/// turn right (with a Chaos knock at 9 s), brake, then reverse. It is a pure
/// function of the step number.
pub fn scripted_input(step: u32) -> InputFrame {
    let second = step / PHYSICS_HZ;
    let (throttle, steer, buttons) = match second {
        0 => (0, 0, 0),                // settle on the suspension
        1..=2 => (127, 0, 0),          // full throttle
        3 => (127, 0, BUTTON_HOP),     // Hop while driving (held: still only one Hop)
        4 => (127, 0, BUTTON_BOOST),   // Boost
        5..=7 => (80, 100, 0),         // throttle and turn left
        8 | 10 => (80, -100, 0),       // throttle and turn right
        9 => (80, -100, BUTTON_CHAOS), // turn right and get knocked (once)
        11..=12 => (-127, 0, 0),       // brake
        _ => (-90, 30, 0),             // reverse while turning
    };
    InputFrame {
        throttle,
        steer,
        buttons,
    }
}

/// The scripted controller throttles for `step`: a half-strength lift pulse, then S_FL
/// during the left turn. The car is steady on the ground both times, so the thruster
/// interlock (SPEC §7.4) cuts them; the trace still covers the nozzle forces through
/// Hop and Boost, whose feed-forward the interlock never cuts.
pub fn scripted_throttles(step: u32) -> [f32; NOZZLE_COUNT] {
    let second = step / PHYSICS_HZ;
    let mut throttles = [0.0; NOZZLE_COUNT];
    match second {
        2 => throttles[..4].fill(0.5), // all four lift nozzles at half
        6 => throttles[4] = 0.8,       // S_FL, nose-right yaw, during the left turn
        _ => {}
    }
    throttles
}

/// Runs one physics step of the script: like a real controller, the throttles are
/// set only at 60 Hz and the world holds them in between.
pub fn step_scripted(world: &mut World, step: u32) {
    if world.is_control_step() {
        world.set_controller_throttles(scripted_throttles(step));
    }
    world.step(scripted_input(step));
}

/// Why the golden trace could not run.
#[derive(Debug, thiserror::Error)]
pub enum GoldenTraceError {
    #[error(transparent)]
    Config(#[from] VehicleConfigError),

    #[error(transparent)]
    Modes(#[from] ModesConfigError),

    #[error(transparent)]
    Snapshot(#[from] SnapshotError),

    #[error("golden trace: could not encode an event: {0}")]
    EventEncoding(#[from] postcard::Error),
}

/// Runs the golden trace with the frozen golden car.
pub fn run_golden_trace() -> Result<GoldenTraceResult, GoldenTraceError> {
    let config = VehicleConfig::from_toml_str(GOLDEN_VEHICLE_TOML)?;
    let modes = ModesConfig::from_toml_str(GOLDEN_MODES_TOML)?;
    let mut world = World::new_on_flat_ground(
        &config,
        modes.realistic,
        DEFAULT_GROUND_FRICTION,
        GOLDEN_TRACE_SEED,
    );

    let mut hash = FNV_OFFSET_BASIS;
    for step in 0..GOLDEN_TRACE_STEPS {
        step_scripted(&mut world, step);
        hash = hash_world_state(hash, &world);
        // Events are part of the sim's output too, so they must be deterministic.
        for event in world.drain_events() {
            hash = fnv1a_add_bytes(hash, &postcard::to_allocvec(&event)?);
        }
    }
    hash = fnv1a_add_bytes(hash, &world.snapshot()?);

    Ok(GoldenTraceResult {
        steps: GOLDEN_TRACE_STEPS,
        hash_hex: format!("{hash:016x}"),
        final_position_m: world.chassis_pose().position_m,
    })
}

/// Folds the car's position, rotation and velocities into `hash`.
fn hash_world_state(mut hash: u64, world: &World) -> u64 {
    let pose = world.chassis_pose();
    let groups = [
        &pose.position_m[..],
        &pose.rotation_xyzw[..],
        &world.linear_velocity_m_s()[..],
        &world.angular_velocity_rad_s()[..],
    ];
    for values in groups {
        for value in values {
            hash = fnv1a_add_bytes(hash, &value.to_bits().to_le_bytes());
        }
    }
    hash
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_script_starts_still_and_then_accelerates() {
        assert_eq!(scripted_input(0).throttle, 0);
        assert_eq!(scripted_input(PHYSICS_HZ).throttle, 127);
    }
}

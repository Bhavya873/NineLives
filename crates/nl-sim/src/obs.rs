//! Gathering what the observation (`nl_rules::obs`) is built from out of the world.

use crate::world::World;
use nl_rules::car_state::CarState;
use nl_rules::obs::{ObsInputs, Observation};

/// The observation of `world`'s car, whose state is `state`.
pub fn observe(world: &World, state: &CarState) -> Observation {
    let inputs = ObsInputs {
        suspension_compressions: world.suspension_compressions(),
        air_fraction: world.air_fraction(),
        unlimited_air: world.mode().unlimited_air,
        hop_boost: *world.hop_boost(),
        driver: world.last_input(),
        terrain_probe_heights_m: world.terrain_probe_heights_m(),
        prev_action: world.controller_throttles(),
        heading_error_sin_cos: world.heading_error_sin_cos(),
    };
    nl_rules::obs::observe(state, &inputs)
}

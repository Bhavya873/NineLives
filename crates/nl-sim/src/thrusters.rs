//! Putting the thrusters' push (`nl_rules::thrusters`) on Rapier's chassis.

use rapier3d::prelude::*;

use nl_rules::conventions::NOZZLE_COUNT;
use nl_rules::thrusters::{full_throttle_force_body_n, scaled_push_n};
use nl_rules::vehicle_config::ThrusterConfig;

/// Adds every nozzle's push to the chassis for this step and returns the total push,
/// which the air tank pays for. Call after `reset_forces`, since Rapier keeps added
/// forces until they are reset.
///
/// `thrust_scale` multiplies every nozzle's maximum force (mode scale × tank gate).
pub fn apply_nozzle_forces(
    body: &mut RigidBody,
    thrusters: &ThrusterConfig,
    effective_throttles: [f32; NOZZLE_COUNT],
    thrust_scale: f32,
) -> f32 {
    let pose = *body.position();
    let mut total_force_n = 0.0;
    for (nozzle, throttle) in thrusters.nozzles.iter().zip(effective_throttles) {
        if throttle <= 0.0 {
            continue;
        }
        let force_body_n =
            scaled_push_n(full_throttle_force_body_n(nozzle), throttle, thrust_scale);
        total_force_n += force_body_n.length();
        // Rotate the push and its point from the body frame into the world frame.
        let force_world_n = pose.rotation * force_body_n;
        let point_world_m = pose * Vector::from_array(nozzle.position_m);
        body.add_force_at_point(force_world_n, point_world_m, true);
    }
    total_force_n
}

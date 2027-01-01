//! Capturing a play moment (`nl_rules::play_moment`) from the world.

use crate::world::World;
use nl_rules::play_moment::{
    MomentCourse, MomentMode, MomentWind, PLAY_MOMENT_VERSION, PlayMoment, PlayMomentError,
};
use nl_rules::provenance::default_physics_hash;
use nl_rules::wind::WindLevel;

/// The moment of `world`'s car now. `course`, `mode` and `wind_level` say what the
/// world was built and set with, which it cannot tell by name itself. Refused if the
/// car is outside what a moment may hold (e.g. faster than `max_speed_m_s`).
pub fn moment_of_world(
    world: &World,
    course: MomentCourse,
    mode: MomentMode,
    wind_level: WindLevel,
) -> Result<PlayMoment, PlayMomentError> {
    let motion = world.chassis_motion();
    let moment = PlayMoment {
        v: PLAY_MOMENT_VERSION,
        physics_hash: default_physics_hash(),
        course,
        mode,
        wind: MomentWind {
            level: wind_level,
            yaw_rad: world.wind_direction_yaw_rad(),
        },
        position_m: motion.pose.position_m,
        rotation_xyzw: motion.pose.rotation_xyzw,
        velocity_m_s: motion.linear_velocity_m_s,
        spin_rad_s: motion.angular_velocity_rad_s,
        air_kg: world.air_kg(),
    };
    moment.validated()
}

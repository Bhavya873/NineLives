//! What the driver bot (`nl_rules::driver_bot`) sees of the world.

use rapier3d::prelude::Vector;

use crate::world::World;
use nl_rules::driver_bot::BotView;

/// What the bot sees of `world`'s car now.
pub fn bot_view(world: &World) -> BotView {
    let rotation = world.chassis_pose().rotation();
    let forward = rotation * Vector::X;
    let right = rotation * Vector::Z;
    BotView {
        position_m: world.chassis_pose().position_m,
        forward: forward.to_array(),
        right: right.to_array(),
        speed_m_s: world.forward_speed_m_s(),
        hop_active: world.hop_boost().hop_active(),
        on_wheels: world.wheels_touching_count() > 0,
    }
}

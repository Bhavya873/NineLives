// What the driver's steering and pedal ask of the wheels (SPEC §7.3), as in
// crates/nl-sim/src/car.rs. No physics engine here.
#pragma once

#include "ninelives/config.hpp"

namespace ninelives {

// Per wheel. A brake is an impulse per physics step, as in vehicle.toml.
struct WheelCommand {
    float engine_force_n;
    float brake_impulse_n_s;
};

// The front-wheel angle one step later. Positive turns left.
float next_steering_angle(const SteeringConfig& steering, float angle_rad, float steer_fraction,
                          float forward_speed_m_s, float dt_s);

// `pedal` is -1..1: forward, or brake then reverse.
WheelCommand engine_and_brake(const DriveConfig& drive, float pedal, float forward_speed_m_s);

}  // namespace ninelives

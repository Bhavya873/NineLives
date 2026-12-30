// Steering rate and speed limits, and engine, brake and reverse (SPEC §7.3).
#include "ninelives/drive.hpp"

#include <algorithm>
#include <cmath>

#include "ninelives/conventions.hpp"

namespace ninelives {
namespace {

// The force limit at low speed, then the engine's power shared over four wheels.
float engine_force_limit_n(const DriveConfig& drive, float speed_m_s) {
    const float power_limited_n =
        drive.max_engine_power_w / (static_cast<float>(kWheelCount) * std::abs(speed_m_s));
    return std::min(drive.max_engine_force_per_wheel_n, power_limited_n);
}

}  // namespace

float next_steering_angle(const SteeringConfig& steering, float angle_rad, float steer_fraction,
                          float forward_speed_m_s, float dt_s) {
    const float progress =
        std::clamp(std::abs(forward_speed_m_s) / steering.high_speed_m_s, 0.0F, 1.0F);
    const float limit_rad =
        steering.max_angle_low_speed_rad +
        (steering.max_angle_high_speed_rad - steering.max_angle_low_speed_rad) * progress;
    const float max_change_rad = steering.max_rate_rad_s * dt_s;
    const float change_rad =
        std::clamp(steer_fraction * limit_rad - angle_rad, -max_change_rad, max_change_rad);
    return angle_rad + change_rad;
}

WheelCommand engine_and_brake(const DriveConfig& drive, float pedal, float forward_speed_m_s) {
    const float full_engine_n = engine_force_limit_n(drive, forward_speed_m_s);
    if (pedal > 0.0F) {
        if (forward_speed_m_s >= drive.max_speed_m_s) {
            return {0.0F, 0.0F};
        }
        return {pedal * full_engine_n, 0.0F};
    }
    if (pedal < 0.0F) {
        if (forward_speed_m_s > drive.reverse_below_speed_m_s) {
            return {0.0F, -pedal * drive.brake_impulse_per_wheel_n_s};
        }
        if (forward_speed_m_s <= -drive.max_reverse_speed_m_s) {
            return {0.0F, 0.0F};
        }
        return {pedal * full_engine_n, 0.0F};
    }
    return {0.0F, drive.rolling_resistance_impulse_per_wheel_n_s};
}

}  // namespace ninelives

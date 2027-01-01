// The values the simulator reads from configs/vehicle.toml, modes.toml and scenarios.toml.
// Each is checked as crates/nl-rules checks it; errors name the file and field.
// Vectors are in the repo's body frame (+X forward, +Y up, +Z right).
#pragma once

#include <array>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "ninelives/conventions.hpp"

namespace ninelives {

struct DragConfig {
    float air_density_kg_m3;
    std::array<float, 3> drag_area_m2;
    std::array<float, 3> center_of_pressure_offset_m;
};

struct WheelConfig {
    float radius_m;
    float suspension_rest_length_m;
    float suspension_max_travel_m;
    // The three suspension rates are per kg of car mass.
    float suspension_stiffness_per_kg;
    float suspension_compression_damping_per_kg;
    float suspension_relaxation_damping_per_kg;
    float max_suspension_force_n;
    float bump_stop_start_m;
    float bump_stop_rate_per_kg;
    float friction_slip;
};

struct DriveConfig {
    float max_engine_force_per_wheel_n;
    float max_engine_power_w;
    float max_speed_m_s;
    float max_reverse_speed_m_s;
    // Per wheel per physics step, in N·s.
    float brake_impulse_per_wheel_n_s;
    float rolling_resistance_impulse_per_wheel_n_s;
    float reverse_below_speed_m_s;
};

struct SteeringConfig {
    float max_angle_low_speed_rad;
    float max_angle_high_speed_rad;
    float high_speed_m_s;
    float max_rate_rad_s;
};

struct ThrusterConfig {
    float valve_time_constant_s;
    float exhaust_speed_m_s;
    // Push of each nozzle at full throttle in a x1 mode, in nozzle order.
    std::array<float, kNozzleCount> max_force_n;
};

struct VehicleConfig {
    float dry_mass_kg;
    DragConfig drag;
    WheelConfig wheels;
    DriveConfig drive;
    SteeringConfig steering;
    ThrusterConfig thrusters;
};

struct ModeConfig {
    float thrust_scale;
    bool unlimited_air;
    float tank_capacity_kg;
    float refill_kg_s;
    std::size_t refill_min_wheels;
    float refill_delay_s;
    float empty_fade_fraction;
};

struct WindLevelConfig {
    float mean_speed_m_s;
    float gust_std_m_s;
    float gust_time_constant_s;
};

// The tank's gas at one density, on the curve it follows as it empties.
struct CurvePoint {
    float density_kg_m3;
    float pressure_pa;
    float temperature_k;
};

// The `[pressure_air]` table of modes.toml (configs/pressure_air.toml).
struct PressureAirConfig {
    float tank_volume_m3;
    float tank_fill_kg;
    std::array<float, 3> tank_centre_m;
    float regulator_pressure_pa;
    float nozzle_exit_pressure_pa;
    float heat_capacity_ratio;
    float nitrogen_gas_constant_j_per_kg_k;
    float sea_level_pressure_pa;
    float sea_level_temperature_k;
    float lapse_rate_k_per_m;
    float troposphere_top_m;
    float air_gas_constant_j_per_kg_k;
    float standard_gravity_m_s2;
    // At least two rows, each above the one before in all three values.
    std::vector<CurvePoint> curve;
};

VehicleConfig parse_vehicle_config(std::string_view vehicle_toml);
// `mode` is "realistic" or "arcade".
ModeConfig parse_mode_config(std::string_view modes_toml, const std::string& mode);
// None when modes.toml has no `[pressure_air]` table: the constant air model.
std::optional<PressureAirConfig> parse_pressure_air(std::string_view modes_toml);
// `level` is "off", "breeze" or "storm": the [wind.<level>] table of scenarios.toml.
WindLevelConfig parse_wind_config(std::string_view scenarios_toml, const std::string& level);

}  // namespace ninelives

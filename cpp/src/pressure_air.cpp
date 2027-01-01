// The pressure air model: the tank's curve, the choked nozzle equations and the atmosphere.
#include "ninelives/pressure_air.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <utility>

#include "ninelives/error.hpp"

namespace ninelives {
namespace {

// How far, as a share, the curve's last density may stop short of a full tank's.
constexpr float kFullDensitySlack = 1e-4F;

constexpr NozzleFlow kEmpty{0.0F, std::numeric_limits<float>::infinity()};

void require(bool passed, const char* problem) {
    if (!passed) {
        throw Error(std::string("modes.toml: pressure_air.") + problem);
    }
}

}  // namespace

PressureAir::PressureAir(PressureAirConfig config) : config_(std::move(config)) {
    const float gamma = config_.heat_capacity_ratio;
    const float spread = gamma - 1.0F;
    const float half = (gamma + 1.0F) / 2.0F;
    // Exit over regulator pressure, from which the exit Mach number and area follow.
    const float exit_share = config_.nozzle_exit_pressure_pa / config_.regulator_pressure_pa;
    const float exit_mach_squared =
        2.0F / spread * (std::pow(exit_share, -spread / gamma) - 1.0F);
    exit_area_ratio_ =
        std::pow((1.0F + spread / 2.0F * exit_mach_squared) / half, half / spread) /
        std::sqrt(exit_mach_squared);
    const float momentum = 2.0F * gamma * gamma / spread *
                           std::pow(1.0F / half, (gamma + 1.0F) / spread) *
                           (1.0F - std::pow(exit_share, spread / gamma));
    vacuum_thrust_coefficient_ = std::sqrt(momentum) + exit_share * exit_area_ratio_;
    const float choke_ratio = std::pow(half, gamma / spread);
    full_density_kg_m3_ = config_.tank_fill_kg / config_.tank_volume_m3;
    flow_coefficient_ = std::sqrt(gamma) * std::pow(1.0F / half, half / spread);
    lowest_pressure_ratio_ =
        std::max(choke_ratio, exit_area_ratio_ / vacuum_thrust_coefficient_);
    full_thrust_per_throat_pa_ = config_.regulator_pressure_pa * vacuum_thrust_coefficient_ -
                                 config_.sea_level_pressure_pa * exit_area_ratio_;
    pressure_exponent_ = config_.standard_gravity_m_s2 /
                         (config_.air_gas_constant_j_per_kg_k * config_.lapse_rate_k_per_m);

    const CurvePoint& first = config_.curve.front();
    const CurvePoint& last = config_.curve.back();
    require(last.density_kg_m3 >= full_density_kg_m3_ * (1.0F - kFullDensitySlack),
            "curve must reach the density of a full tank");
    require(config_.regulator_pressure_pa <= last.pressure_pa,
            "regulator_pressure_pa must not be above a full tank's");
    require(config_.regulator_pressure_pa >
                config_.sea_level_pressure_pa * lowest_pressure_ratio_,
            "regulator_pressure_pa is too low to push at sea level");
    require(first.pressure_pa <=
                outside_pressure_pa(config_.troposphere_top_m) * lowest_pressure_ratio_,
            "curve must start below the pressure that empties the tank");
}

NozzleFlow PressureAir::nozzle_flow(float fill_share, float height_m) const {
    const std::optional<CurvePoint> tank = tank_at(fill_share * full_density_kg_m3_);
    if (!tank) {
        return kEmpty;
    }
    const float nozzle_pa = std::min(tank->pressure_pa, config_.regulator_pressure_pa);
    const float outside_pa = outside_pressure_pa(height_m);
    if (nozzle_pa <= outside_pa * lowest_pressure_ratio_) {
        return kEmpty;
    }
    const float thrust_per_throat_pa =
        nozzle_pa * vacuum_thrust_coefficient_ - outside_pa * exit_area_ratio_;
    const float characteristic_speed_m_s =
        std::sqrt(config_.nitrogen_gas_constant_j_per_kg_k * tank->temperature_k) /
        flow_coefficient_;
    return {thrust_per_throat_pa / full_thrust_per_throat_pa_,
            thrust_per_throat_pa / nozzle_pa * characteristic_speed_m_s};
}

float PressureAir::outside_temperature_k(float height_m) const {
    return config_.sea_level_temperature_k -
           config_.lapse_rate_k_per_m * std::min(height_m, config_.troposphere_top_m);
}

float PressureAir::outside_pressure_pa(float height_m) const {
    return config_.sea_level_pressure_pa *
           std::pow(outside_temperature_k(height_m) / config_.sea_level_temperature_k,
                    pressure_exponent_);
}

float PressureAir::air_density_kg_m3(float height_m) const {
    return outside_pressure_pa(height_m) /
           (config_.air_gas_constant_j_per_kg_k * outside_temperature_k(height_m));
}

Vec3 PressureAir::tank_centre_m() const {
    return {config_.tank_centre_m[0], config_.tank_centre_m[1], config_.tank_centre_m[2]};
}

std::optional<CurvePoint> PressureAir::tank_at(float density_kg_m3) const {
    const std::vector<CurvePoint>& curve = config_.curve;
    const auto high = std::partition_point(
        curve.begin(), curve.end(),
        [&](const CurvePoint& point) { return point.density_kg_m3 < density_kg_m3; });
    if (high == curve.begin()) {
        if (high->density_kg_m3 <= density_kg_m3) {
            return *high;
        }
        return std::nullopt;
    }
    if (high == curve.end()) {
        return curve.back();
    }
    const CurvePoint& low = *(high - 1);
    const float share = (density_kg_m3 - low.density_kg_m3) /
                        (high->density_kg_m3 - low.density_kg_m3);
    const auto between = [share](float from, float to) { return from + share * (to - from); };
    return CurvePoint{density_kg_m3, between(low.pressure_pa, high->pressure_pa),
                      between(low.temperature_k, high->temperature_k)};
}

}  // namespace ninelives

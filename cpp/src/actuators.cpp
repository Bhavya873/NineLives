// The valve lag and air tank rules (SPEC §7.4, §7.5).
#include "ninelives/actuators.hpp"

#include <algorithm>
#include <cmath>

#include "ninelives/error.hpp"

namespace ninelives {

void Valves::update(const Throttles& commanded, float dt_s, float time_constant_s) {
    const float step_fraction = 1.0F - std::exp(-dt_s / time_constant_s);
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        const float target = std::isnan(commanded[i]) ? 0.0F : std::clamp(commanded[i], 0.0F, 1.0F);
        open_[i] += (target - open_[i]) * step_fraction;
    }
}

float AirTank::fill_share() const {
    if (mode_.unlimited_air) {
        return 1.0F;
    }
    return std::clamp(air_kg_ / mode_.tank_capacity_kg, 0.0F, 1.0F);
}

NozzleFlow AirTank::flow(const std::optional<PressureAir>& pressure, float height_m,
                         float exhaust_speed_m_s) const {
    if (pressure) {
        return pressure->nozzle_flow(fill_share(), height_m);
    }
    return {thrust_gate(), exhaust_speed_m_s};
}

float AirTank::thrust_gate() const {
    if (mode_.unlimited_air) {
        return 1.0F;
    }
    const float fade_start_kg = mode_.empty_fade_fraction * mode_.tank_capacity_kg;
    return std::clamp(air_kg_ / fade_start_kg, 0.0F, 1.0F);
}

void AirTank::use_air(float total_force_n, float exhaust_speed_m_s, float dt_s) {
    float used_kg = total_force_n / exhaust_speed_m_s * dt_s;
    if (used_kg > 0.0F) {
        idle_s_ = 0.0F;
    }
    if (!mode_.unlimited_air) {
        used_kg = std::min(used_kg, air_kg_);
        air_kg_ -= used_kg;
    }
    air_used_kg_ += used_kg;
}

void AirTank::refill(std::size_t wheels_touching, float dt_s) {
    const bool rested = idle_s_ >= mode_.refill_delay_s;
    idle_s_ += dt_s;
    if (wheels_touching >= mode_.refill_min_wheels && rested) {
        air_kg_ = std::min(air_kg_ + mode_.refill_kg_s * dt_s, mode_.tank_capacity_kg);
    }
}

void AirTank::set_air_kg(float air_kg) {
    if (!std::isfinite(air_kg)) {
        throw Error("air_kg must be a finite number");
    }
    air_kg_ = std::clamp(air_kg, 0.0F, mode_.tank_capacity_kg);
}

}  // namespace ninelives

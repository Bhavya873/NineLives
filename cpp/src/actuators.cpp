// The valve lag and air tank rules (SPEC §7.4, §7.5).
#include "ninelives/actuators.hpp"

#include <algorithm>
#include <cmath>

#include <cstdlib>
#include <fstream>

#include "ninelives/error.hpp"
#include "ninelives/real_air.hpp"

namespace ninelives {

const RealAir& real_air() {
    static const RealAir loaded = [] {
        RealAir r;
        if (const char* path = std::getenv("NL_AIR_TABLE")) {
            std::ifstream in(path);
            float g = 0.0F;
            float v = 0.0F;
            while (in >> g >> v) {
                r.gate.push_back(g);
                r.exhaust.push_back(v);
            }
            if (r.gate.size() < 2) {
                throw Error("NL_AIR_TABLE has no rows");
            }
        }
        const char* w = std::getenv("NL_AIR_WEIGHT");
        r.weighs = w != nullptr && w[0] == '1';
        if (const char* s = std::getenv("NL_SHELL_KG")) {
            r.shell_kg = std::atof(s);
        }
        return r;
    }();
    return loaded;
}

float RealAir::at(const std::vector<float>& t, float fill) {
    const float x = std::clamp(fill, 0.0F, 1.0F) * static_cast<float>(t.size() - 1);
    const auto i = std::min(static_cast<std::size_t>(x), t.size() - 2);
    const float f = x - static_cast<float>(i);
    return t[i] + (t[i + 1] - t[i]) * f;
}

void Valves::update(const Throttles& commanded, float dt_s, float time_constant_s) {
    const float step_fraction = 1.0F - std::exp(-dt_s / time_constant_s);
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        const float target = std::isnan(commanded[i]) ? 0.0F : std::clamp(commanded[i], 0.0F, 1.0F);
        open_[i] += (target - open_[i]) * step_fraction;
    }
}

float AirTank::thrust_gate() const {
    if (mode_.unlimited_air) {
        return 1.0F;
    }
    if (real_air().has_table()) {
        return RealAir::at(real_air().gate, air_kg_ / mode_.tank_capacity_kg);
    }
    const float fade_start_kg = mode_.empty_fade_fraction * mode_.tank_capacity_kg;
    return std::clamp(air_kg_ / fade_start_kg, 0.0F, 1.0F);
}

void AirTank::use_air(float total_force_n, float exhaust_speed_m_s, float dt_s) {
    if (real_air().has_table()) {
        exhaust_speed_m_s = RealAir::at(real_air().exhaust, air_kg_ / mode_.tank_capacity_kg);
    }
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

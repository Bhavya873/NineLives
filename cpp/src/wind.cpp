// Mean wind and Ornstein-Uhlenbeck gusts (SPEC §7.2).
#include "ninelives/wind.hpp"

#include <cmath>
#include <numbers>

#include "ninelives/error.hpp"

namespace ninelives {

Wind::Wind(const WindLevelConfig& level, std::uint64_t seed)
    : level_(level), seed_(seed), rng_(seed) {
    direction_yaw_rad_ = uniform() * 2.0F * std::numbers::pi_v<float>;
}

void Wind::restart() {
    const float direction_yaw_rad = direction_yaw_rad_;
    *this = Wind(level_, seed_);
    direction_yaw_rad_ = direction_yaw_rad;
}

void Wind::set_direction(float yaw_rad) {
    if (!std::isfinite(yaw_rad)) {
        throw Error("wind direction must be a finite angle");
    }
    direction_yaw_rad_ = yaw_rad;
    gust_m_s_.fill(0.0F);
}

void Wind::step(float dt_s) {
    if (level_.gust_std_m_s == 0.0F) {
        return;
    }
    const float keep = std::exp(-dt_s / level_.gust_time_constant_s);
    const float kick = level_.gust_std_m_s * std::sqrt(1.0F - keep * keep);
    for (float& gust : gust_m_s_) {
        gust = keep * gust + kick * gaussian();
    }
}

std::array<float, 3> Wind::velocity_m_s() const {
    const float speed = level_.mean_speed_m_s;
    return {speed * std::cos(direction_yaw_rad_) + gust_m_s_[0], 0.0F,
            -speed * std::sin(direction_yaw_rad_) + gust_m_s_[1]};
}

// std's distributions differ between libraries; these are the same everywhere.
float Wind::uniform() {
    constexpr int kFloatBits = 24;
    return std::ldexp(static_cast<float>(rng_() >> (64 - kFloatBits)), -kFloatBits);
}

float Wind::gaussian() {
    // Box-Muller; 1 - uniform() is never zero.
    const float radius = std::sqrt(-2.0F * std::log(1.0F - uniform()));
    return radius * std::cos(2.0F * std::numbers::pi_v<float> * uniform());
}

}  // namespace ninelives

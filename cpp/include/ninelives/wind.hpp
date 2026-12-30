// Wind (SPEC §7.2): a steady wind plus Ornstein-Uhlenbeck gusts, as in
// crates/nl-sim/src/wind.rs. Vectors are in the repo's world frame (+Y up). The gust
// sequence comes from a different generator than Rust's, so a seed gives other gusts.
#pragma once

#include <array>
#include <cstdint>
#include <random>

#include "ninelives/config.hpp"

namespace ninelives {

class Wind {
public:
    Wind(const WindLevelConfig& level, std::uint64_t seed);

    // Gusts start again from the seed; the direction stays.
    void restart();

    // Blows towards this heading about +Y: 0 along +X, positive turning left.
    void set_direction(float yaw_rad);
    // Moves the gust on by `dt_s`.
    void step(float dt_s);
    std::array<float, 3> velocity_m_s() const;

private:
    float uniform();
    float gaussian();

    WindLevelConfig level_;
    std::uint64_t seed_;
    float direction_yaw_rad_ = 0.0F;
    std::array<float, 2> gust_m_s_{};
    std::mt19937_64 rng_;
};

}  // namespace ninelives

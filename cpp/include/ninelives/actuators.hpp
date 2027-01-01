// The thruster valves and the air tank: the same rules and f32 arithmetic as
// crates/nl-rules/src/thrusters.rs and tank.rs. No physics engine here.
#pragma once

#include <optional>

#include "ninelives/config.hpp"
#include "ninelives/conventions.hpp"
#include "ninelives/pressure_air.hpp"

namespace ninelives {

class Valves {
public:
    // Moves every valve `dt_s` toward its command with a first-order lag (SPEC §7.4).
    // Commands are clamped to 0..1; NaN counts as 0.
    void update(const Throttles& commanded, float dt_s, float time_constant_s);
    void close_all() { open_.fill(0.0F); }
    const Throttles& effective() const { return open_; }

private:
    Throttles open_{};
};

class AirTank {
public:
    explicit AirTank(const ModeConfig& mode) : mode_(mode), air_kg_(mode.tank_capacity_kg) {}

    float air_kg() const { return air_kg_; }
    float air_used_kg() const { return air_used_kg_; }
    // Seconds since air was last used.
    float idle_s() const { return idle_s_; }
    // Air left as a fraction of capacity; 1 when air is unlimited.
    float fill_share() const;
    // The constant model's multiplier on all thrust: 1, fading to 0 over the last of the
    // tank (SPEC §7.5).
    float thrust_gate() const;
    // What all thrust is multiplied by and how fast the gas leaves, `height_m` above sea
    // level: from `pressure` if there is that model, else `thrust_gate` and
    // `exhaust_speed_m_s`.
    NozzleFlow flow(const std::optional<PressureAir>& pressure, float height_m,
                    float exhaust_speed_m_s) const;
    // Pays for `total_force_n` of thrust held for `dt_s`.
    void use_air(float total_force_n, float exhaust_speed_m_s, float dt_s);
    // Call after use_air each step.
    void refill(std::size_t wheels_touching, float dt_s);
    void set_air_kg(float air_kg);

private:
    ModeConfig mode_;
    float air_kg_;
    float air_used_kg_ = 0.0F;
    float idle_s_ = 0.0F;
};

}  // namespace ninelives

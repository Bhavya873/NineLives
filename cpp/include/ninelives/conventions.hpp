// Fixed project conventions (SPEC §4), mirrored from crates/nl-rules/src/conventions.rs.
// The trace test (tests/test_trace.cpp) checks the time step, gravity, tyre roll influence
// and nozzle order against Rust; keep the rest in step by hand.
#pragma once

#include <array>
#include <cstddef>
#include <string_view>

namespace ninelives {

inline constexpr int kPhysicsHz = 120;
inline constexpr float kPhysicsDtS = 1.0F / kPhysicsHz;
inline constexpr float kGravityMS2 = 9.81F;
// Longest reported height above the ground (crates/nl-rules/src/car_state.rs).
inline constexpr double kMaxHeightM = 20.0;

inline constexpr std::size_t kNozzleCount = 10;
inline constexpr std::size_t kWheelCount = 4;
inline constexpr std::array<std::string_view, kNozzleCount> kNozzleNames = {
    "L_FL", "L_FR", "L_RL", "L_RR", "S_FL", "S_RL", "S_FR", "S_RR", "B_L", "B_R"};
// The URDF's suffix for each wheel, in the fixed wheel order.
inline constexpr std::array<std::string_view, kWheelCount> kWheelNames = {"fl", "fr", "rl", "rr"};
// How much of a tyre's sideways force rolls the car: Rapier's raycast wheel puts it close to
// the height of the centre of mass (rapier3d `Wheel::roll_influence`). Without this the car
// rolls over in hard turns, which the game's car does not.
inline constexpr double kTyreRollInfluence = 0.1;
// The first two wheels steer.
inline constexpr std::size_t kSteeredWheelCount = 2;

using Throttles = std::array<float, kNozzleCount>;

}  // namespace ninelives

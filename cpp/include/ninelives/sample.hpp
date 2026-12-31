// What a recording keeps of a car after one physics step, and of the world around it.
// Fixed size, so copying one allocates nothing. Vectors are in the repo's axes.
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include "ninelives/conventions.hpp"
#include "ninelives/frames.hpp"

namespace ninelives {

enum class CarPart : std::uint8_t { body, roof, tyre_fl, tyre_fr, tyre_rl, tyre_rr };

// A point where the car touches the ground, and the force there.
struct GroundContact {
    CarPart part = CarPart::body;
    Vec3 position_m{};
    // On the car, in the world frame.
    Vec3 force_n{};
    // Negative when the surfaces overlap, and never positive while the contact pushes.
    // MuJoCo finds a fast part's contact before the surfaces meet, and its number is then
    // not the gap between them.
    double distance_m = 0.0;
};

// Most ground contacts one sample holds: the body's 32 and 16 for the tyres together. PD on
// random cars, 1,000 runs each from seed 28,620,000, reached 18 in all on Stage D, 10 on F.
inline constexpr std::size_t kMaxGroundContacts = 48;

// Pose and velocities are those at the end of the step. The sensors, contacts and forces
// describe its start, which is when MuJoCo evaluates them.
struct RunSample {
    Vec3 position_m{};
    Quat rotation_xyzw{};
    Vec3 linear_velocity_m_s{};
    Vec3 angular_velocity_rad_s{};
    Throttles valve_command{};
    Throttles valve_opening{};
    std::array<double, kNozzleCount> thrust_n{};
    float air_kg = 0.0F;
    float air_used_kg = 0.0F;
    float tank_idle_s = 0.0F;
    float thrust_gate = 0.0F;
    float steering_angle_rad = 0.0F;
    std::array<bool, kWheelCount> wheel_contact{};
    std::array<double, kWheelCount> suspension_m{};
    std::array<double, kWheelCount> suspension_m_s{};
    std::array<double, kWheelCount> wheel_spin_rad_s{};
    Vec3 accelerometer_m_s2{};
    Vec3 gyro_rad_s{};
    Quat orientation_xyzw{};
    std::size_t contact_count = 0;
    std::array<GroundContact, kMaxGroundContacts> contacts{};
};

enum class Shape : std::uint8_t { plane, box, hull };

// A fixed part of the world the car can hit.
struct Obstacle {
    std::string name;
    Shape shape = Shape::plane;
    Vec3 position_m{};
    Quat rotation_xyzw{};
    // Box only, along its own axes.
    Vec3 half_size_m{};
    // Hull only: its corners, in its own axes.
    std::vector<Vec3> points_m{};
};

}  // namespace ninelives

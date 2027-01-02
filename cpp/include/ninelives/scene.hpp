// What a car's world holds beside the flat ground, and how its contacts respond. The
// defaults are an empty world and the contact settings the simulator ships with. Vectors
// and quaternions are in the repo's axes (+X forward, +Y up, +Z right).
#pragma once

#include <array>
#include <variant>
#include <vector>

#include "ninelives/frames.hpp"

namespace ninelives {

struct Box {
    Vec3 centre_m{};
    Vec3 half_size_m{};
    Quat rotation_xyzw{0.0, 0.0, 0.0, 1.0};
};

// The convex hull of at least four points that are not all in one plane.
struct Hull {
    std::vector<Vec3> points_m;
};

using Solid = std::variant<Box, Hull>;

// A rectangle of slippery ground at height 0. It runs `length_m` from `pos_m` along its
// heading and is `width_m` across. It is no geom: while a wheel's centre is over it, that
// tyre's sliding friction is at most `grip`.
struct GripPatch {
    Vec3 pos_m{};
    // About +Y: a positive yaw swings +X towards -Z.
    double yaw_rad = 0.0;
    double length_m = 0.0;
    double width_m = 0.0;
    double grip = 0.0;
};

// MuJoCo's solver reference and impedance (mjsGeom solref and solimp).
struct ContactResponse {
    std::array<double, 2> solref{0.02, 1.0};
    std::array<double, 5> solimp{0.9, 0.95, 0.001, 0.5, 2.0};
};

struct ContactSettings {
    // The body and roof boxes, and everything fixed in the world.
    ContactResponse body;
    // The tyres, whose settings decide their contacts.
    ContactResponse tyre;
    // Sliding friction of the body and the world. Tyres use the vehicle config's grip.
    double body_friction = 1.0;
    // Fixed solids push this far before the surfaces meet. The ground never does.
    double early_margin_m = 0.0;
    // MuJoCo's mjENBL_SPECULATIVE: contacts for geoms that would meet within the step, so
    // a fast car is stopped at a surface instead of deep inside it
    // (docs/research/hard-hits.md).
    bool speculative = true;
};

struct Scene {
    std::vector<Solid> solids;
    ContactSettings contact;
};

}  // namespace ninelives

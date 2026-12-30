// The two sets of axes. The repo is +Y up, +Z right; the URDF and MuJoCo are +Z up,
// +Y left. So a repo vector (x, y, z) is (x, -z, y) in MuJoCo, and quaternions turn the
// same way (their real part is unchanged).
#pragma once

#include <array>

namespace ninelives {

using Vec3 = std::array<double, 3>;
// Unit quaternion in the order x, y, z, w, as crates/nl-sim uses.
using Quat = std::array<double, 4>;

constexpr Vec3 to_mujoco(const Vec3& repo) { return {repo[0], -repo[2], repo[1]}; }

constexpr Vec3 to_repo(const Vec3& mujoco) { return {mujoco[0], mujoco[2], -mujoco[1]}; }

}  // namespace ninelives

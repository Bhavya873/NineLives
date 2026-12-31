// The car's momentum and energy, shared by the conservation tests and the hard hits.
#pragma once

#include <algorithm>

#include "ninelives/error.hpp"
#include "ninelives/simulator.hpp"

namespace energy {

// The car's momentum and energy now, in the repo's world axes.
struct State {
    ninelives::Vec3 momentum_n_s;
    // About the car's centre of mass.
    ninelives::Vec3 angular_momentum_n_m_s;
    // Gravity and motion; MuJoCo does not know the springs, which are actuators.
    double energy_j;
};

// mj_step leaves the derived quantities one step old, so they are worked out again on a
// copy of the state.
class Probe {
public:
    explicit Probe(const ninelives::Simulator& sim)
        : sim_(sim), copy_(mj_makeData(&sim.model().mujoco())) {
        if (!copy_) {
            throw ninelives::Error("MuJoCo could not allocate the probe's state");
        }
    }

    State measure() {
        const mjModel& model = sim_.model().mujoco();
        const int chassis = sim_.model().ids().chassis_body;
        mj_copyData(copy_.get(), &model, &sim_.mujoco_data());
        mj_forward(&model, copy_.get());
        mj_subtreeVel(&model, copy_.get());
        mj_energyPos(&model, copy_.get());
        mj_energyVel(&model, copy_.get());
        const mjtNum* velocity = copy_->subtree_linvel + 3 * chassis;
        const mjtNum* spin = copy_->subtree_angmom + 3 * chassis;
        const double mass_kg = model.body_subtreemass[chassis];
        return {ninelives::to_repo(
                    {mass_kg * velocity[0], mass_kg * velocity[1], mass_kg * velocity[2]}),
                ninelives::to_repo({spin[0], spin[1], spin[2]}),
                copy_->energy[0] + copy_->energy[1]};
    }

    // The copy the last `measure` worked out, with its geoms where they are now.
    mjData& data() { return *copy_; }

private:
    const ninelives::Simulator& sim_;
    ninelives::DataPtr copy_;
};

// vehicle.toml: springs of 50 * 1800 N/m, a bump stop of 300 * 1800 N/m past 0.14 m, and
// a 40 kN cap, reached at (40000 + 540000 * 0.14) / 630000 = 0.1835 m.
inline double spring_energy_j(double compression_m) {
    constexpr double kSpring = 90'000.0;
    constexpr double kBump = 540'000.0;
    constexpr double kBumpStartM = 0.14;
    constexpr double kMaxForceN = 40'000.0;
    constexpr double kCappedAtM = (kMaxForceN + kBump * kBumpStartM) / (kSpring + kBump);
    const double q = std::clamp(compression_m, 0.0, kCappedAtM);
    const double on_bump = std::max(q - kBumpStartM, 0.0);
    return 0.5 * kSpring * q * q + 0.5 * kBump * on_bump * on_bump +
           kMaxForceN * std::max(compression_m - kCappedAtM, 0.0);
}

inline double compression_m(const ninelives::Simulator& sim, std::size_t wheel) {
    return sim.mujoco_data().qpos[sim.model().ids().wheels[wheel].suspension_qpos];
}

// The energy of the four suspension springs.
inline double springs_j(const ninelives::Simulator& sim) {
    double total_j = 0.0;
    for (std::size_t wheel = 0; wheel < ninelives::kWheelCount; ++wheel) {
        total_j += spring_energy_j(compression_m(sim, wheel));
    }
    return total_j;
}

// The work of the tyre roll correction over the MuJoCo step just taken, of `dt_s`. With no
// air it is the only torque applied to the chassis.
inline double correction_work_j(const ninelives::Simulator& sim,
                                const ninelives::Vec3& spin_before_rad_s, double dt_s) {
    const mjtNum* applied =
        sim.mujoco_data().xfrc_applied + 6 * sim.model().ids().chassis_body + 3;
    const ninelives::Vec3 torque = ninelives::to_repo({applied[0], applied[1], applied[2]});
    const ninelives::Vec3 spin_after_rad_s = sim.pose().angular_velocity_rad_s;
    double work_j = 0.0;
    for (std::size_t i = 0; i < 3; ++i) {
        work_j += torque[i] * 0.5 * (spin_before_rad_s[i] + spin_after_rad_s[i]) * dt_s;
    }
    return work_j;
}

}  // namespace energy

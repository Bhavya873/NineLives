// The car's momentum and energy, shared by the conservation tests and the hard hits.
#pragma once

#include <algorithm>

#include "ninelives/config.hpp"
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

// The suspension springs of one vehicle config: rates per kg of the car's dry mass, a bump
// stop past `bump_start_m`, and a force cap.
struct Springs {
    double stiffness_n_m;
    double bump_stiffness_n_m;
    double bump_start_m;
    double max_force_n;
};

inline Springs springs_of(const ninelives::VehicleConfig& vehicle) {
    const ninelives::WheelConfig& wheels = vehicle.wheels;
    const double mass_kg = static_cast<double>(vehicle.dry_mass_kg);
    return {static_cast<double>(wheels.suspension_stiffness_per_kg) * mass_kg,
            static_cast<double>(wheels.bump_stop_rate_per_kg) * mass_kg,
            static_cast<double>(wheels.bump_stop_start_m),
            static_cast<double>(wheels.max_suspension_force_n)};
}

inline double spring_energy_j(const Springs& springs, double compression_m) {
    // The compression at which the force reaches the cap, past the bump stop's start.
    const double capped_at_m =
        (springs.max_force_n + springs.bump_stiffness_n_m * springs.bump_start_m) /
        (springs.stiffness_n_m + springs.bump_stiffness_n_m);
    const double q = std::clamp(compression_m, 0.0, capped_at_m);
    const double on_bump = std::max(q - springs.bump_start_m, 0.0);
    return 0.5 * springs.stiffness_n_m * q * q +
           0.5 * springs.bump_stiffness_n_m * on_bump * on_bump +
           springs.max_force_n * std::max(compression_m - capped_at_m, 0.0);
}

inline double compression_m(const ninelives::Simulator& sim, std::size_t wheel) {
    return sim.mujoco_data().qpos[sim.model().ids().wheels[wheel].suspension_qpos];
}

// The energy of the four suspension springs.
inline double springs_j(const ninelives::Simulator& sim, const Springs& springs) {
    double total_j = 0.0;
    for (std::size_t wheel = 0; wheel < ninelives::kWheelCount; ++wheel) {
        total_j += spring_energy_j(springs, compression_m(sim, wheel));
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

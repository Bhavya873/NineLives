// Drive, brake, steering and tyre grip.
#include <algorithm>
#include <cmath>
#include <string>

#include "check.hpp"

namespace {

using check::step_for;
using ninelives::Controls;
using ninelives::Simulator;

constexpr double kGravity = 9.81;

double speed_x(const Simulator& sim) { return sim.pose().linear_velocity_m_s[0]; }

// Average deceleration of a forward roll over half a second.
double slowing_m_s2(Simulator& sim, const Controls& controls) {
    const double before = speed_x(sim);
    step_for(sim, 60, controls);
    return (before - speed_x(sim)) / 0.5;
}

void drives_forward_brakes_and_reverses(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    step_for(sim, 120);
    step_for(sim, 240, {.pedal = 1.0});
    // The rear wheels give 2 * 7.2 kN; the unloaded front ones only what they grip, so
    // between 8 and 16 m/s2 (the latter is all four at 7.2 kN).
    check::that(speed_x(sim) > 16.0 && speed_x(sim) < 32.0,
                "speed after 2 s: " + std::to_string(speed_x(sim)));
    check::near(sim.pose().position_m[2], 0.0, 0.05, "drives straight");

    // Each brake asks 40 N·s * 120 /s = 4.8 kN, but the unloaded rear tyres grip less:
    // 1849 a = 9600 + 1.9 (8829 - 1800 a 0.594 / 2.6), so a = 10.0 m/s2 before drag.
    check::near(slowing_m_s2(sim, {.pedal = -1.0}), 10.0, 0.5, "braking");

    step_for(sim, 600, {.pedal = -1.0});
    check::near(speed_x(sim), -8.0, 0.3, "reverse speed");
}

void coasts_down_with_rolling_resistance(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    step_for(sim, 240, {.pedal = 1.0});
    step_for(sim, 60);
    // 0.72 kN of rolling resistance and about 0.25 kN of drag on 1849 kg.
    check::near(slowing_m_s2(sim, {}), 0.53, 0.15, "coasting");
}

void steers_left_for_positive_steer(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    step_for(sim, 120);
    step_for(sim, 40, {.steer = 1.0});
    check::near(sim.steering_angle_rad(), 0.5, 1e-4, "commanded angle");
    // Turning a parked tyre scrubs it, so the knuckles take a moment longer.
    step_for(sim, 80, {.steer = 1.0});
    for (const int qpos : sim.model().ids().steering_qpos) {
        check::near(sim.mujoco_data().qpos[qpos], 0.5, 0.005, "knuckle angle");
    }

    step_for(sim, 180, {.pedal = 0.3, .steer = 0.3});
    check::that(sim.car_state().angular_velocity_body_rad_s[1] > 0.1, "yaws left");
    check::that(sim.pose().position_m[2] < -0.1, "moves left, towards -Z");
}

// The game's car grips at 1.9 g sideways and still does not roll over, because its tyre
// forces act near the height of the centre of mass.
void stays_on_its_wheels_in_a_full_lock_turn(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    step_for(sim, 120);
    step_for(sim, 240, {.pedal = 1.0});
    double lowest_up = 1.0;
    for (int step = 0; step < 240; ++step) {
        sim.step({.steer = 1.0});
        lowest_up = std::min(lowest_up, -sim.car_state().gravity_dir_body[1]);
    }
    check::that(lowest_up > 0.98, "rolled to up alignment " + std::to_string(lowest_up));
}

// With grip below the drive and brake forces, the tyres slide at friction_slip * g.
void tyres_grip_up_to_friction_slip(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    setup.vehicle_toml =
        check::replaced(setup.vehicle_toml, "friction_slip = 1.9", "friction_slip = 0.5");
    Simulator sim(setup);

    step_for(sim, 120);
    step_for(sim, 360, {.pedal = 1.0});
    check::near(slowing_m_s2(sim, {.pedal = -1.0}), 0.5 * kGravity, 0.4, "sliding lengthwise");

    sim.reset();
    step_for(sim, 120);
    sim.reset({.position_m = sim.pose().position_m, .linear_velocity_m_s = {0.0, 0.0, 8.0}});
    step_for(sim, 30);
    const double before = sim.pose().linear_velocity_m_s[2];
    step_for(sim, 60);
    const double sideways = (before - sim.pose().linear_velocity_m_s[2]) / 0.5;
    check::near(sideways, 0.5 * kGravity, 0.4, "sliding sideways");
}

void the_engine_does_nothing_in_the_air(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    // Without air, so a falling car cannot drift.
    setup.vehicle_toml = check::replaced(setup.vehicle_toml, "air_density_kg_m3 = 1.2",
                                         "air_density_kg_m3 = 0.0");
    Simulator sim(setup);
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    step_for(sim, 120, {.pedal = 1.0});

    check::near(speed_x(sim), 0.0, 1e-6, "forward speed");
    for (const auto& wheel : sim.model().ids().wheels) {
        check::near(sim.mujoco_data().qvel[wheel.spin_dof], 0.0, 1e-6, "wheel spin");
    }
}

// Upside down with the wheels pushed into the ground: the tyres touch, but as in the game
// that contact gives no drive and no refill.
void wheels_do_not_count_upside_down(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    // No wait before a refill, so one step on counted wheels would add air.
    setup.modes_toml =
        check::replaced(setup.modes_toml, "refill_delay_s = 0.5", "refill_delay_s = 0.0");
    Simulator sim(setup);
    sim.reset({.position_m = {0.0, -0.5, 0.0}, .rotation_xyzw = {1.0, 0.0, 0.0, 0.0}});
    sim.set_air_kg(100.0F);
    for (const auto& wheel : sim.model().ids().wheels) {
        check::that(sim.mujoco_data().sensordata[wheel.contact_sensor] > 0.0, "tyre touches");
    }
    for (const bool touching : sim.car_state().wheel_contact) {
        check::that(!touching, "car state reports no wheel contact");
    }
    for (const bool touching : sim.sensors().wheel_contact) {
        check::that(!touching, "sensors report no wheel contact");
    }

    sim.step({.pedal = 1.0});
    for (const auto& wheel : sim.model().ids().wheels) {
        check::near(sim.mujoco_data().qfrc_applied[wheel.spin_dof], 0.0, 0.0, "drive torque");
    }

    check::near(sim.tank().air_kg(), 100.0, 0.0, "air after a step upside down");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"drives, brakes and reverses", drives_forward_brakes_and_reverses},
         {"coasts down", coasts_down_with_rolling_resistance},
         {"steers left for positive steer", steers_left_for_positive_steer},
         {"tyres grip up to friction_slip", tyres_grip_up_to_friction_slip},
         {"stays on its wheels in a full-lock turn", stays_on_its_wheels_in_a_full_lock_turn},
         {"the engine does nothing in the air", the_engine_does_nothing_in_the_air},
         {"wheels do not count upside down", wheels_do_not_count_upside_down}});
}

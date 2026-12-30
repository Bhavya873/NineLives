// The car in MuJoCo against hand-worked values: falling, hovering, each nozzle's twist,
// the tank, the suspension and the air.
#include <cmath>
#include <limits>
#include <string>

#include "check.hpp"

namespace {

using check::step_for;
using ninelives::Controls;
using ninelives::Simulator;
using ninelives::SimulatorSetup;
using ninelives::Vec3;

constexpr double kDt = 1.0 / 120.0;
constexpr double kGravity = 9.81;
constexpr double kMassKg = 1800.0;

SimulatorSetup no_air(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    setup.vehicle_toml = check::replaced(setup.vehicle_toml, "air_density_kg_m3 = 1.2",
                                         "air_density_kg_m3 = 0.0");
    return setup;
}

Controls lift(float throttle) {
    Controls controls;
    for (std::size_t i = 0; i < 4; ++i) {
        controls.throttles[i] = throttle;
    }
    return controls;
}

void falls_freely(const std::string& repo) {
    Simulator sim(no_air(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    step_for(sim, 120);

    // Semi-implicit Euler: v_n = -g n dt and y_n = y_0 - g dt^2 n (n + 1) / 2.
    check::near(sim.pose().linear_velocity_m_s[1], -kGravity, 1e-6, "speed after 1 s");
    check::near(sim.pose().position_m[1], 100.0 - kGravity * kDt * kDt * 120 * 121 / 2.0, 1e-6,
                "height after 1 s");
}

void hovers_when_thrust_equals_weight(const std::string& repo) {
    Simulator sim(no_air(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    // Four lift nozzles of 12 kN each.
    const Controls hover = lift(static_cast<float>(kMassKg * kGravity / 48'000.0));
    step_for(sim, 60, hover);  // the valves settle
    const double before_m_s = sim.pose().linear_velocity_m_s[1];
    step_for(sim, 120, hover);

    const double acceleration = sim.pose().linear_velocity_m_s[1] - before_m_s;
    // The hanging wheels bob on their soft end stops, moving the chassis a little.
    check::near(acceleration, 0.0, 0.01, "vertical acceleration in hover");
    check::near(sim.car_state().angular_velocity_body_rad_s[2], 0.0, 1e-6, "pitch rate");
}

struct NozzleTwist {
    const char* name;
    // r x F at full throttle about the centre of mass, repo body axes, from vehicle.toml.
    Vec3 torque_n_m;
};

constexpr std::array<NozzleTwist, ninelives::kNozzleCount> kTwists{{
    {"L_FL", {10'200.0, 0.0, 19'200.0}},
    {"L_FR", {-10'200.0, 0.0, 19'200.0}},
    {"L_RL", {10'200.0, 0.0, -19'200.0}},
    {"L_RR", {-10'200.0, 0.0, -19'200.0}},
    {"S_FL", {2'000.0, -5'600.0, 0.0}},
    {"S_RL", {2'000.0, 5'600.0, 0.0}},
    {"S_FR", {-2'000.0, 5'600.0, 0.0}},
    {"S_RR", {-2'000.0, -5'600.0, 0.0}},
    {"B_L", {0.0, -3'200.0, 0.0}},
    {"B_R", {0.0, 3'200.0, 0.0}},
}};

void each_nozzle_twists_the_car_the_right_way(const std::string& repo) {
    Simulator sim(no_air(repo));
    for (std::size_t nozzle = 0; nozzle < ninelives::kNozzleCount; ++nozzle) {
        const std::string name = kTwists[nozzle].name;
        sim.reset({.position_m = {0.0, 100.0, 0.0}});
        Controls controls;
        controls.throttles[nozzle] = 1.0F;
        sim.step(controls);

        const double opening = sim.valves().effective()[nozzle];
        const mjtNum* torque = sim.mujoco_data().qfrc_actuator + sim.model().ids().root_dof + 3;
        const Vec3 measured = ninelives::to_repo({torque[0], torque[1], torque[2]});
        for (std::size_t axis = 0; axis < 3; ++axis) {
            check::near(measured[axis], kTwists[nozzle].torque_n_m[axis] * opening, 0.01,
                        name + " torque axis " + std::to_string(axis));
        }

        step_for(sim, 5, controls);
        const Vec3 spin = sim.car_state().angular_velocity_body_rad_s;
        for (std::size_t axis = 0; axis < 3; ++axis) {
            const double wanted = kTwists[nozzle].torque_n_m[axis];
            if (wanted != 0.0) {
                check::that(spin[axis] * wanted > 0.0,
                            name + " spins the wrong way about axis " + std::to_string(axis));
            }
        }
    }
}

void full_lift_drains_80_kg_a_second(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    step_for(sim, 120, lift(1.0F));

    // The valve lag loses r / (1 - r) steps of flow, r = exp(-dt / 0.03 s).
    const double r = std::exp(-kDt / 0.03);
    const double expected_kg = 80.0 * kDt * (120.0 - r / (1.0 - r));
    check::near(sim.tank().air_used_kg(), expected_kg, 0.01, "air used in 1 s");
    check::near(sim.tank().air_kg(), 260.0 - expected_kg, 0.01, "air left");
}

void an_empty_tank_pushes_nothing(const std::string& repo) {
    Simulator sim(no_air(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    sim.set_air_kg(0.0F);
    step_for(sim, 60, lift(1.0F));

    check::near(sim.pose().linear_velocity_m_s[1], -kGravity * 0.5, 1e-6, "still free fall");
    check::near(sim.tank().air_used_kg(), 0.0, 0.0, "air used");
}

void arcade_pushes_twice_as_hard_and_never_runs_out(const std::string& repo) {
    auto setup = no_air(repo);
    setup.mode = "arcade";
    Simulator sim(setup);
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    step_for(sim, 60, lift(1.0F));
    const double before_m_s = sim.pose().linear_velocity_m_s[1];
    step_for(sim, 60, lift(1.0F));

    check::near(sim.pose().linear_velocity_m_s[1] - before_m_s,
                (96'000.0 / kMassKg - kGravity) * 0.5, 0.1, "speed gained in 0.5 s");
    check::near(sim.tank().air_kg(), 260.0, 0.0, "air left");
    check::that(sim.tank().air_used_kg() > 100.0F, "air used is still counted");
}

// The chassis alone weighs 1683.984 kg; each spring of 50 * 1800 N/m carries a quarter.
constexpr double kRestCompressionM = 1683.984 * kGravity / 4.0 / 90'000.0;  // 0.04589
// Wheels extended: 0.3 m of suspension plus the 0.34 m tyre.
constexpr double kRestHeightM = 0.64 - kRestCompressionM;  // 0.5941
// MuJoCo's contacts are soft, so a loaded tyre sinks a little into the ground.
constexpr double kMaxSinkM = 0.001;

void rests_at_the_hand_worked_height(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    step_for(sim, 600);

    for (const double compression : sim.sensors().suspension_m) {
        check::near(compression, kRestCompressionM, 1e-4, "spring compression");
    }
    const double height_m = sim.pose().position_m[1];
    check::that(height_m <= kRestHeightM && height_m > kRestHeightM - kMaxSinkM,
                "rest height " + std::to_string(height_m));
    check::near(sim.sensors().accelerometer_m_s2[1], kGravity, 0.01, "accelerometer at rest");
    check::near(sim.sensors().gyro_rad_s[0], 0.0, 1e-3, "gyro at rest");
    check::near(sim.sensors().orientation_xyzw[3], 1.0, 1e-6, "level");
}

void settles_on_four_wheels_and_stays_still(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    sim.reset({.position_m = {0.0, 0.9, 0.0}});  // a small drop
    step_for(sim, 360);
    const Vec3 settled = sim.pose().position_m;

    for (int step = 0; step < 1200; ++step) {
        sim.step({});
        for (const bool touching : sim.sensors().wheel_contact) {
            check::that(touching, "a wheel lifted at step " + std::to_string(step));
        }
        const Vec3 velocity = sim.pose().linear_velocity_m_s;
        check::near(std::hypot(velocity[0], velocity[1], velocity[2]), 0.0, 0.005, "speed");
    }
    for (std::size_t axis = 0; axis < 3; ++axis) {
        check::near(sim.pose().position_m[axis], settled[axis], 0.002, "drift over 10 s");
    }
}

void the_bump_stop_joins_past_its_start(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    setup.vehicle_toml = check::replaced(setup.vehicle_toml, "bump_stop_start_m = 0.14",
                                         "bump_stop_start_m = 0.02");
    Simulator sim(setup);
    step_for(sim, 600);

    // 90000 q + 300 * 1800 * (q - 0.02) = 1683.984 g / 4
    const double expected_m = (1683.984 * kGravity / 4.0 + 540'000.0 * 0.02) / 630'000.0;
    check::near(sim.sensors().suspension_m[0], expected_m, 1e-4, "compression on the stop");
}

void the_suspension_never_exceeds_its_force_limit(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    setup.vehicle_toml = check::replaced(setup.vehicle_toml, "max_suspension_force_n = 40000.0",
                                         "max_suspension_force_n = 3000.0");
    Simulator sim(setup);
    step_for(sim, 360);

    const auto& wheel = sim.model().ids().wheels[0];
    const int output = sim.model().mujoco().actuator_outadr[wheel.suspension_actuator];
    check::near(sim.mujoco_data().actuator_force[output], -3000.0, 0.0, "force at the cap");
    // The body meets the ground at 0.19 m of compression and holds the rest of the weight.
    check::that(sim.sensors().suspension_m[0] > 0.18, "too weak a spring gives way");
}

struct DragCase {
    Vec3 velocity_m_s;
    std::size_t axis;
    // -0.5 * 1.2 kg/m3 * CdA * (10 m/s)^2
    double force_n;
    // What the drag slows at first: the whole car, or only the chassis along the
    // suspension, whose wheels carry on upwards.
    double mass_kg;
};

void drag_depends_on_the_body_axis(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    for (const DragCase& drag : {DragCase{{10.0, 0.0, 0.0}, 0, -36.0, kMassKg},
                                 DragCase{{0.0, 10.0, 0.0}, 1, -480.0, 1683.984},
                                 DragCase{{0.0, 0.0, 10.0}, 2, -330.0, kMassKg}}) {
        sim.reset({.position_m = {0.0, 100.0, 0.0}, .linear_velocity_m_s = drag.velocity_m_s});
        sim.step({});
        const double gravity_m_s = drag.axis == 1 ? -kGravity * kDt : 0.0;
        const double change =
            sim.pose().linear_velocity_m_s[drag.axis] - drag.velocity_m_s[drag.axis];
        // The turning it causes moves the chassis origin a little too.
        check::near((change - gravity_m_s) / kDt, drag.force_n / drag.mass_kg, 0.002,
                    "drag deceleration on axis " + std::to_string(drag.axis));
    }
}

void a_side_slip_yaws_and_rolls_through_the_centre_of_pressure(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0}, .linear_velocity_m_s = {0.0, 0.0, 10.0}});
    sim.step({});

    // r = (-0.3, 0.1, 0), F = (0, 0, -330): r x F = (-33, -99, 0) N·m.
    const Vec3 spin = sim.car_state().angular_velocity_body_rad_s;
    check::that(spin[0] < 0.0 && spin[1] < 0.0, "rolls and yaws with the force behind and above");
}

// The same controls after a reset give the same flight, gusts and all.
void reset_replays_the_gusts(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    setup.wind = "storm";
    Simulator sim(setup);
    const auto fly = [&sim] {
        sim.reset({.position_m = {0.0, 100.0, 0.0}});
        step_for(sim, 120);
        return sim.qpos();
    };
    sim.set_wind_direction(0.0F);
    const std::vector<double> first = fly();
    check::that(fly() == first, "a second flight differs");
}

void wind_pushes_a_resting_car_downwind(const std::string& repo) {
    auto setup = check::repo_setup(repo);
    setup.wind = "breeze";
    setup.scenarios_toml = check::replaced(setup.scenarios_toml, "gust_std_m_s = 1.5",
                                           "gust_std_m_s = 0.0");
    Simulator sim(setup);
    sim.reset({.position_m = {0.0, 100.0, 0.0}});
    sim.set_wind_direction(0.0F);  // towards +X
    sim.step({});

    // 0.5 * 1.2 * 0.6 m2 * (5 m/s)^2 = 9 N
    check::near(sim.pose().linear_velocity_m_s[0] / kDt, 9.0 / kMassKg, 1e-4, "acceleration");
}

void refills_while_parked(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    step_for(sim, 120);
    sim.set_air_kg(100.0F);
    step_for(sim, 120);

    check::near(sim.tank().air_kg(), 120.0, 0.01, "20 kg/s for 1 s on four wheels");
}

void refuses_bad_states_and_reports_divergence(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    const double nan = std::numeric_limits<double>::quiet_NaN();
    check::throws([&] { sim.reset({.position_m = {nan, 1.0, 0.0}}); }, "position_m");
    check::throws([&] { sim.reset({.rotation_xyzw = {0.0, 0.0, 0.0, 0.0}}); }, "rotation_xyzw");
    check::throws([&] { sim.step({.pedal = nan}); }, "pedal");
    check::throws([&] { sim.step({.steer = nan}); }, "steer");

    sim.reset({.position_m = {0.0, 100.0, 0.0}, .linear_velocity_m_s = {1e12, 0.0, 0.0}});
    check::throws([&] { step_for(sim, 10); }, "simulation broke");
    sim.reset();
    sim.step({});
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"falls freely", falls_freely},
         {"hovers when thrust equals weight", hovers_when_thrust_equals_weight},
         {"each nozzle twists the car the right way", each_nozzle_twists_the_car_the_right_way},
         {"full lift drains 80 kg a second", full_lift_drains_80_kg_a_second},
         {"an empty tank pushes nothing", an_empty_tank_pushes_nothing},
         {"arcade pushes twice as hard", arcade_pushes_twice_as_hard_and_never_runs_out},
         {"rests at the hand-worked height", rests_at_the_hand_worked_height},
         {"settles on four wheels and stays still", settles_on_four_wheels_and_stays_still},
         {"the bump stop joins past its start", the_bump_stop_joins_past_its_start},
         {"the suspension keeps its force limit", the_suspension_never_exceeds_its_force_limit},
         {"drag depends on the body axis", drag_depends_on_the_body_axis},
         {"a side slip yaws and rolls",
          a_side_slip_yaws_and_rolls_through_the_centre_of_pressure},
         {"reset replays the gusts", reset_replays_the_gusts},
         {"wind pushes downwind", wind_pushes_a_resting_car_downwind},
         {"refills while parked", refills_while_parked},
         {"refuses bad states and reports divergence", refuses_bad_states_and_reports_divergence}});
}

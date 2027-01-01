// The pressure air model (configs/pressure_air.toml): nozzle flow and atmosphere against
// hand-worked and published values, the gas' weight, momentum as it leaves, and the thrust
// and gas used in the trace that crates/nl-sim/src/pressure_trace_tests.rs writes from PD's
// predictor.
#include <array>
#include <sstream>
#include <string>
#include <vector>

#include "check.hpp"
#include "ninelives/error.hpp"
#include "ninelives/pressure_air.hpp"

namespace {

using check::Weighed;
using check::weigh;
using ninelives::Controls;
using ninelives::DataPtr;
using ninelives::DrawnCar;
using ninelives::kNozzleCount;
using ninelives::Pose;
using ninelives::PressureAir;
using ninelives::RunSample;
using ninelives::Simulator;
using ninelives::Vec3;

constexpr double kG = 9.81;
constexpr double kDryKg = 1700.0;
// configs/pressure_air.toml's tank_centre_m, forward of the origin.
constexpr double kTankForwardM = -0.3;
const Pose kHigh{.position_m = {0.0, 100.0, 0.0}};

PressureAir repo_model(const std::string& repo) {
    const auto config =
        ninelives::parse_pressure_air(check::reported_pressure_setup(repo).modes_toml);
    check::that(config.has_value(), "the setup has the pressure model");
    return PressureAir(*config);
}

Controls lift_and_boost(float throttle) {
    Controls controls = check::lift(throttle);
    controls.throttles[8] = throttle;
    controls.throttles[9] = throttle;
    return controls;
}

double thrust_n(const Simulator& sim) {
    RunSample sample;
    sim.sample(sample);
    double total = 0.0;
    for (const double push : sample.thrust_n) {
        total += push;
    }
    return total;
}

// The values worked by hand in crates/nl-rules/src/pressure_air.rs.
void the_choked_nozzles_match_the_hand_worked_values(const std::string& repo) {
    const PressureAir air = repo_model(repo);

    const auto full = air.nozzle_flow(1.0F, 0.0F);
    check::near(full.gate, 1.0, 0.0, "full gate");
    check::near(full.exhaust_speed_m_s, 622.5, 0.5, "full exhaust speed");
    check::near(80000.0 / full.exhaust_speed_m_s, 128.5, 0.1, "kg/s at 80 kN");

    const auto low = air.nozzle_flow(40.0F / 250.0F, 0.0F);
    check::near(low.gate, 0.3933, 2e-3, "gate at 40 kg");
    check::near(low.exhaust_speed_m_s, 342.8, 1.5, "exhaust speed at 40 kg");

    check::near(air.nozzle_flow(1.0F, 5000.0F).gate, 1.0381, 1e-3, "gate at 5000 m");
    check::near(air.nozzle_flow(0.03F, 0.0F).gate, 0.0, 0.0, "gate under 2.605 atmospheres");
    check::that(air.nozzle_flow(0.04F, 0.0F).gate > 0.0F, "4 % of the fill still pushes");
}

// U.S. Standard Atmosphere, 1976, Table I (configs/pressure_air.toml), at geopotential heights.
void the_atmosphere_matches_its_published_table(const std::string& repo) {
    const PressureAir air = repo_model(repo);
    constexpr std::array<std::array<double, 3>, 4> table = {{{0.0, 101325.0, 1.2250},
                                                              {1000.0, 89875.0, 1.1116},
                                                              {5000.0, 54019.0, 0.7361},
                                                              {11000.0, 22632.0, 0.3639}}};

    for (const auto& [height_m, pressure_pa, density_kg_m3] : table) {
        const auto height = static_cast<float>(height_m);
        check::near(air.outside_pressure_pa(height), pressure_pa, 10.0, "pressure");
        check::near(air.air_density_kg_m3(height), density_kg_m3, 1e-3, "density");
    }
}

void the_tank_pays_for_thrust_and_the_car_loses_that_mass(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    sim.reset(kHigh);

    sim.step(lift_and_boost(1.0F));

    // The first step leaves a full tank at 100 m, where 623.1 N s costs a kilogram.
    const double used_kg = sim.tank().air_used_kg();
    check::near(thrust_n(sim) / 120.0 / used_kg, 623.1, 0.5, "impulse per kg");
    for (int i = 0; i < 60; ++i) {
        sim.step(lift_and_boost(1.0F));
        check::near(sim.tank().air_kg() + sim.tank().air_used_kg(), 250.0, 1e-3, "gas");
        check::near(weigh(sim).mass_kg, kDryKg + sim.tank().air_kg(), 0.01, "mass");
    }
    check::that(sim.tank().air_kg() < 150.0F, "half a second of 160 kN drains the tank");
    check::near(sim.current_car().mass_kg, kDryKg, 0.01, "the drawn car leaves the gas out");
}

void the_gas_weighs_where_the_tank_is(const std::string& repo) {
    auto plain = check::reported_pressure_setup(repo);
    plain.modes_toml = check::read(repo + "/configs/modes_reported.toml");
    const Weighed dry = weigh(Simulator(plain));
    Simulator sim(check::reported_pressure_setup(repo));

    for (const double gas_kg : {250.0, 125.0, 0.0, 250.0}) {
        sim.set_air_kg(static_cast<float>(gas_kg));
        const Weighed whole = weigh(sim);

        const double mass_kg = kDryKg + gas_kg;
        const double forward_m =
            (dry.centre_m[0] * kDryKg + kTankForwardM * gas_kg) / mass_kg;
        const double arm_m = kTankForwardM - dry.centre_m[0];
        const double added = kDryKg * gas_kg / mass_kg * arm_m * arm_m;
        check::near(whole.mass_kg, mass_kg, 0.01, "mass");
        check::near(whole.centre_m[0], forward_m, 1e-5, "centre of mass");
        check::near(whole.inertia[0], dry.inertia[0], 0.01, "roll inertia");
        check::near(whole.inertia[4], dry.inertia[4] + added, 0.01, "pitch inertia");
        check::near(whole.inertia[8], dry.inertia[8] + added, 0.01, "yaw inertia");
    }
}

// MuJoCo's own constants, worked out from scratch for the gas in the tank now, against the
// ones the simulator blends after each step.
void the_next_step_matches_a_car_built_at_that_mass(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    check::step_for(sim, 120);
    sim.set_air_kg(100.0F);
    const mjModel& blended = sim.model().mujoco();
    const ninelives::ModelPtr exact(mj_copyModel(nullptr, &blended));
    const DataPtr scratch(mj_makeData(exact.get()));
    mj_setConst(exact.get(), scratch.get());

    for (int i = 0; i < blended.nbody; ++i) {
        check::near(blended.body_subtreemass[i], exact->body_subtreemass[i], 1e-9, "subtree");
    }
    for (int i = 0; i < 2 * blended.nbody; ++i) {
        const double want = exact->body_invweight0[i];
        check::near(blended.body_invweight0[i], want, 2e-3 * want, "body inverse weight");
    }
    for (int i = 0; i < blended.nv; ++i) {
        const double want = exact->dof_invweight0[i];
        check::near(blended.dof_invweight0[i], want, 2e-3 * want, "dof inverse weight");
        check::near(blended.dof_M0[i], exact->dof_M0[i], 1e-9 * exact->dof_M0[i], "dof_M0");
    }

    const DataPtr with_blend(mj_copyData(nullptr, &blended, &sim.mujoco_data()));
    const DataPtr with_exact(mj_copyData(nullptr, exact.get(), &sim.mujoco_data()));
    mj_step(&blended, with_blend.get());
    mj_step(exact.get(), with_exact.get());
    for (int i = 0; i < blended.nv; ++i) {
        check::near(with_blend->qvel[i], with_exact->qvel[i], 1e-4, "velocity after a step");
    }
}

void setting_the_air_keeps_the_cars_velocity(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    sim.reset({.position_m = {0.0, 100.0, 0.0},
               .linear_velocity_m_s = {10.0, 2.0, -3.0},
               .angular_velocity_rad_s = {0.4, 0.9, 0.2}});
    const Pose before = sim.pose();

    sim.set_air_kg(30.0F);

    const Pose after = sim.pose();
    for (std::size_t k = 0; k < 3; ++k) {
        check::near(after.linear_velocity_m_s[k], before.linear_velocity_m_s[k], 1e-9, "v");
        check::near(after.angular_velocity_rad_s[k], before.angular_velocity_rad_s[k], 1e-9,
                    "spin");
    }
}

void a_push_moves_the_mass_the_car_has_now(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    for (const double gas_kg : {250.0, 0.0}) {
        sim.reset(kHigh);
        sim.set_air_kg(static_cast<float>(gas_kg));

        sim.push({kDryKg + gas_kg, 0.0, 0.0}, {});

        check::near(sim.pose().linear_velocity_m_s[0], 1.0, 1e-4, "speed gained");
    }
}

// The whole car's linear momentum, wheels included, in MuJoCo's world axes.
Vec3 momentum(const mjModel& model, mjData& data, int chassis) {
    mj_subtreeVel(&model, &data);
    const double mass_kg = model.body_subtreemass[chassis];
    return {mass_kg * data.subtree_linvel[3 * chassis],
            mass_kg * data.subtree_linvel[3 * chassis + 1],
            mass_kg * data.subtree_linvel[3 * chassis + 2]};
}

DataPtr current_state(const Simulator& sim) {
    const mjModel& model = sim.model().mujoco();
    DataPtr data(mj_copyData(nullptr, &model, &sim.mujoco_data()));
    mj_forward(&model, data.get());
    return data;
}

// In the air with no drag, only thrust and gravity push: the car's momentum changes by
// their impulses, less what the leaving gas takes with it at the tank's velocity.
void momentum_balances_as_the_gas_leaves(const std::string& repo) {
    auto setup = check::reported_pressure_setup(repo);
    setup.vehicle_toml = check::replaced(setup.vehicle_toml, "drag_area_m2 = [0.6, 8.0, 5.5]",
                                         "drag_area_m2 = [0.0, 0.0, 0.0]");
    Simulator sim(setup);
    sim.reset({.position_m = {0.0, 100.0, 0.0},
               .linear_velocity_m_s = {20.0, 0.0, 0.0},
               .angular_velocity_rad_s = {0.0, 0.5, 0.0}});
    const mjModel& model = sim.model().mujoco();
    const int chassis = sim.model().ids().chassis_body;
    const int gas = sim.model().ids().gas_body;
    const Vec3 start = momentum(model, *current_state(sim), chassis);
    Vec3 expected = start;

    for (int step = 0; step < 60; ++step) {
        const DataPtr before = current_state(sim);
        const double gas_before_kg = sim.tank().air_kg();
        sim.step(lift_and_boost(0.5F));
        RunSample sample;
        sim.sample(sample);
        const DataPtr after = current_state(sim);

        std::array<mjtNum, 6> tank_velocity{};
        mj_objectVelocity(&model, after.get(), mjOBJ_XBODY, gas, tank_velocity.data(), 0);
        const double left_kg = gas_before_kg - sim.tank().air_kg();
        for (std::size_t i = 0; i < kNozzleCount; ++i) {
            const std::string site = "thrust_" + std::string(ninelives::kNozzleNames[i]);
            const mjtNum* axes =
                before->site_xmat + 9 * mj_name2id(&model, mjOBJ_SITE, site.c_str());
            for (std::size_t k = 0; k < 3; ++k) {
                expected[k] += sample.thrust_n[i] * axes[3 * k] / 120.0;
            }
        }
        expected[2] -= (kDryKg + gas_before_kg) * kG / 120.0;
        for (std::size_t k = 0; k < 3; ++k) {
            expected[k] -= left_kg * tank_velocity[3 + k];
        }
    }

    check::that(sim.tank().air_used_kg() > 50.0F, "enough gas left for the balance to tell");
    const Vec3 end = momentum(model, *current_state(sim), chassis);
    for (std::size_t k = 0; k < 3; ++k) {
        check::near(end[k], expected[k], 50.0, "momentum, N s");
    }
}

// Drag's force on the chassis along the world's x axis and the thrust, after one step of
// full lift from 50 m/s at `height_m`.
std::array<double, 2> drag_and_thrust_at(Simulator& sim, double height_m) {
    sim.reset({.position_m = {0.0, height_m, 0.0}, .linear_velocity_m_s = {50.0, 0.0, 0.0}});
    sim.step(check::lift(1.0F));
    const int chassis = sim.model().ids().chassis_body;
    return {sim.mujoco_data().xfrc_applied[6 * chassis], thrust_n(sim)};
}

void thinner_air_drags_less_and_thrusts_more(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));

    const auto [low_drag_n, low_thrust_n] = drag_and_thrust_at(sim, 100.0);
    const auto [high_drag_n, high_thrust_n] = drag_and_thrust_at(sim, 8000.0);

    // 1.2133 and 0.5252 kg/m3 in the standard atmosphere.
    check::near(low_drag_n, -0.5 * 1.2133 * 0.6 * 50.0 * 50.0, 0.5, "drag at 100 m");
    check::near(high_drag_n / low_drag_n, 0.5252 / 1.2133, 2e-4, "drag ratio");
    // (3.5e6 x 1.5629 - 4.071 x 35600) over the same at 100129 Pa.
    check::near(high_thrust_n / low_thrust_n, 1.0519, 1e-3, "thrust ratio");
}

// Sliding sideways, drag turns the car about its centre of mass from a point fixed on the
// bodywork, 0.3 m behind the dry car's centre: gas aft of that shortens the arm.
void drag_turns_the_car_about_the_mass_it_has_now(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    const mjModel& model = sim.model().mujoco();
    const int chassis = sim.model().ids().chassis_body;
    for (const double gas_kg : {250.0, 0.0}) {
        sim.reset({.position_m = {0.0, 100.0, 0.0}, .linear_velocity_m_s = {0.0, 0.0, 30.0}});
        sim.set_air_kg(static_cast<float>(gas_kg));
        const Vec3 centre = weigh(sim).centre_m;

        sim.step({});

        const mjtNum* applied = sim.mujoco_data().xfrc_applied + 6 * chassis;
        const Vec3 force = ninelives::to_repo({applied[0], applied[1], applied[2]});
        const Vec3 torque = ninelives::to_repo({applied[3], applied[4], applied[5]});
        const mjtNum* link = model.body_ipos + 3 * chassis;
        const Vec3 link_com = ninelives::to_repo({link[0], link[1], link[2]});
        // About the car's centre of mass, from MuJoCo's torque about the chassis link's.
        const double yaw_n_m = torque[1] + (link_com[2] - centre[2]) * force[0] -
                               (link_com[0] - centre[0]) * force[2];
        const double arm_m = -0.3 - kTankForwardM * gas_kg / (kDryKg + gas_kg);
        check::that(force[2] < -2000.0, "a side wind of 30 m/s drags hard");
        check::near(yaw_n_m, -arm_m * force[2], 1.0, "yaw moment of the drag, N m");
    }
}

void an_empty_tank_gives_no_thrust_but_its_gas_still_weighs(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    sim.reset(kHigh);
    sim.set_air_kg(3.0F);

    for (int i = 0; i < 60; ++i) {
        sim.step(lift_and_boost(1.0F));
        check::near(thrust_n(sim), 0.0, 0.0, "thrust");
    }

    check::near(sim.car_state().tank_gate, 0.0, 0.0, "gate");
    check::near(sim.tank().air_kg(), 3.0, 0.0, "gas");
    check::near(weigh(sim).mass_kg, kDryKg + 3.0, 0.01, "mass");
}

void refilling_on_the_ground_adds_mass(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    sim.set_air_kg(100.0F);

    check::step_for(sim, 600);

    check::that(sim.tank().air_kg() > 110.0F, "the tank refilled");
    check::near(weigh(sim).mass_kg, kDryKg + sim.tank().air_kg(), 0.01, "mass");
}

void every_new_car_starts_with_its_own_full_tank(const std::string& repo) {
    Simulator sim(check::reported_pressure_setup(repo));
    DrawnCar drawn = sim.current_car();
    drawn.mass_kg = 1800.0F;
    drawn.tank_capacity_kg = 300.0F;

    sim.set_air_kg(5.0F);
    sim.reset(kHigh);
    check::near(weigh(sim).mass_kg, kDryKg + 250.0, 0.01, "after a reset");
    sim.reset(kHigh, drawn);
    check::near(weigh(sim).mass_kg, 2100.0, 0.01, "a drawn car and its gas");
    check::near(sim.current_car().mass_kg, 1800.0, 0.01, "the drawn car without gas");
    sim.reset(kHigh, std::nullopt);
    check::near(weigh(sim).mass_kg, kDryKg + 250.0, 0.01, "plain again");
    check::near(weigh(Simulator(sim)).mass_kg, kDryKg + 250.0, 0.01, "a copy");
}

void a_bad_value_is_refused_by_name(const std::string& repo) {
    const std::array<std::array<std::string, 3>, 10> cases = {{
        {"tank_volume_m3 = 0.6", "tank_volume_m3 = 0.0", "tank_volume_m3"},
        {"tank_fill_kg = 250.0", "tank_fill_kgs = 250.0", "tank_fill_kg"},
        {"heat_capacity_ratio = 1.4", "heat_capacity_ratio = 1.0", "heat_capacity_ratio"},
        {"[pressure_air]", "[pressure_air]\ntank_colour = 1.0", "tank_colour"},
        {"regulator_pressure_pa = 3500000.0", "regulator_pressure_pa = 150000.0",
         "regulator_pressure_pa"},
        {"nozzle_exit_pressure_pa = 101325.0", "nozzle_exit_pressure_pa = 4000000.0",
         "nozzle_exit_pressure_pa"},
        {"lapse_rate_k_per_m = 0.0065", "lapse_rate_k_per_m = 0.03", "lapse_rate_k_per_m"},
        {"[2.607, 38622.0, 70.00],", "[9.0, 38622.0, 70.00],", "curve"},
        {"[416.667, 49247600.0, 293.15],", "", "curve"},
        {"[2.607, 38622.0, 70.00],", "[2.607, 38622.0],", "curve"},
    }};

    for (const auto& [from, to, named] : cases) {
        auto setup = check::reported_pressure_setup(repo);
        setup.modes_toml = check::replaced(setup.modes_toml, from, to);
        check::throws([&] { const Simulator sim(setup); }, named);
    }
    check::that(!ninelives::parse_pressure_air(check::read(repo + "/configs/modes.toml")),
                "modes.toml alone is the constant model");
}

void matches_the_predictors_thrust_and_gas(const std::string& repo) {
    constexpr double kForceToleranceN = 20.0;
    constexpr double kAirToleranceKg = 1e-3;
    Simulator sim(check::reported_pressure_setup(repo));
    const DrawnCar plain = sim.current_car();
    // Each nozzle's push direction on the level car, in the body frame.
    const DataPtr level = current_state(sim);
    std::array<Vec3, kNozzleCount> direction{};
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        const std::string site = "thrust_" + std::string(ninelives::kNozzleNames[i]);
        const mjtNum* axes =
            level->site_xmat +
            9 * mj_name2id(&sim.model().mujoco(), mjOBJ_SITE, site.c_str());
        direction[i] = ninelives::to_repo({axes[0], axes[3], axes[6]});
    }

    std::istringstream trace(check::read(repo + "/cpp/tests/data/nlsim_pressure_air.csv"));
    std::string line;
    std::getline(trace, line);
    int rows = 0;
    while (std::getline(trace, line)) {
        const std::vector<std::string> row = check::fields(line);
        check::that(row.size() == 13 + kNozzleCount, "row length");
        if (row[7] == "0") {
            DrawnCar car = plain;
            car.tank_capacity_kg = std::stof(row[2]);
            car.thrust_scale = std::stof(row[3]);
            car.unlimited_air = row[4] == "1";
            for (float& force_n : car.max_force_n) {
                force_n *= std::stof(row[5]);
            }
            if (const int stuck = std::stoi(row[6]); stuck >= 0) {
                car.max_force_n.at(static_cast<std::size_t>(stuck)) = 0.0F;
            }
            sim.reset({.position_m = {0.0, std::stod(row[0]), 0.0}}, car);
            sim.set_air_kg(std::stof(row[1]));
        }
        Controls controls;
        for (std::size_t i = 0; i < kNozzleCount; ++i) {
            controls.throttles[i] = std::stof(row[8 + i]);
        }
        // One of the predictor's intervals is two physics steps.
        Vec3 mean_force_n{};
        for (int step = 0; step < 2; ++step) {
            sim.step(controls);
            RunSample sample;
            sim.sample(sample);
            for (std::size_t i = 0; i < kNozzleCount; ++i) {
                for (std::size_t k = 0; k < 3; ++k) {
                    mean_force_n[k] += sample.thrust_n[i] * direction[i][k] / 2.0;
                }
            }
        }
        const std::string at = "row " + std::to_string(rows) + " ";
        for (std::size_t k = 0; k < 3; ++k) {
            check::near(mean_force_n[k], std::stod(row[8 + kNozzleCount + k]),
                        kForceToleranceN, at + "force");
        }
        check::near(sim.tank().air_kg(), std::stod(row[11 + kNozzleCount]), kAirToleranceKg,
                    at + "air left");
        check::near(sim.tank().air_used_kg(), std::stod(row[12 + kNozzleCount]),
                    kAirToleranceKg, at + "air used");
        ++rows;
    }
    check::that(rows == 150, "150 rows, not " + std::to_string(rows));
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"the choked nozzles match the hand-worked values",
          the_choked_nozzles_match_the_hand_worked_values},
         {"the atmosphere matches its published table",
          the_atmosphere_matches_its_published_table},
         {"the tank pays for thrust and the car loses that mass",
          the_tank_pays_for_thrust_and_the_car_loses_that_mass},
         {"the gas weighs where the tank is", the_gas_weighs_where_the_tank_is},
         {"the next step matches a car built at that mass",
          the_next_step_matches_a_car_built_at_that_mass},
         {"setting the air keeps the car's velocity", setting_the_air_keeps_the_cars_velocity},
         {"a push moves the mass the car has now", a_push_moves_the_mass_the_car_has_now},
         {"momentum balances as the gas leaves", momentum_balances_as_the_gas_leaves},
         {"thinner air drags less and thrusts more", thinner_air_drags_less_and_thrusts_more},
         {"drag turns the car about the mass it has now",
          drag_turns_the_car_about_the_mass_it_has_now},
         {"an empty tank gives no thrust but its gas still weighs",
          an_empty_tank_gives_no_thrust_but_its_gas_still_weighs},
         {"refilling on the ground adds mass", refilling_on_the_ground_adds_mass},
         {"every new car starts with its own full tank",
          every_new_car_starts_with_its_own_full_tank},
         {"a bad value is refused by name", a_bad_value_is_refused_by_name},
         {"matches the predictor's thrust and gas", matches_the_predictors_thrust_and_gas}});
}

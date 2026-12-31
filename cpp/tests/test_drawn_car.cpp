// A drawn car: the MuJoCo model holds the drawn mass, centre of mass, inertia and
// frictions, its nozzles push with the drawn forces, and a car that turns plain again is
// bit for bit the car that never changed.
#include <algorithm>
#include <array>
#include <optional>
#include <string>
#include <vector>

#include "check.hpp"
#include "ninelives/error.hpp"

namespace {

using ninelives::Controls;
using ninelives::DrawnCar;
using ninelives::kNozzleCount;
using ninelives::Pose;
using ninelives::Simulator;
using ninelives::Vec3;

constexpr double kG = 9.81;
const Pose kHigh{.position_m = {0.0, 15.0, 0.0}};

// A car unlike the configs' one in every value; `pick` makes different ones.
DrawnCar drawn_car(int pick) {
    const float s = static_cast<float>(pick);
    DrawnCar car{
        .mass_kg = 1650.0F + 130.0F * s,
        .center_of_mass_m = {0.08F - 0.05F * s, -0.06F + 0.04F * s, 0.09F - 0.06F * s},
        .inertia_kg_m2 = {880.0F + 40.0F * s, 3300.0F - 100.0F * s, 2900.0F + 60.0F * s},
        .max_force_n = {},
        .valve_time_constant_s = 0.02F + 0.01F * s,
        .friction_slip = 1.2F + 0.3F * s,
        .ground_friction = 0.6F + 0.2F * s,
        .thrust_scale = 1.1F + 0.3F * s,
        .unlimited_air = true,
        .tank_capacity_kg = 180.0F + 50.0F * s,
    };
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        car.max_force_n[i] = 3000.0F + 700.0F * static_cast<float>(i) + 100.0F * s;
    }
    return car;
}

struct Weighed {
    double mass_kg = 0.0;
    // Repo axes, from the chassis origin.
    Vec3 centre_m{};
    // MuJoCo chassis axes, about the centre of mass, row major.
    std::array<double, 9> inertia{};
};

// Sums every body of the model with its joints at zero, without the simulator's own sum.
Weighed weigh(const Simulator& sim) {
    const mjModel& model = sim.model().mujoco();
    const int chassis = sim.model().ids().chassis_body;
    const ninelives::DataPtr data(mj_makeData(&model));
    mj_kinematics(&model, data.get());
    std::vector<Vec3> at(static_cast<std::size_t>(model.nbody));
    Weighed total;
    Vec3 moment{};
    for (int body = 1; body < model.nbody; ++body) {
        for (int k = 0; k < 3; ++k) {
            at[static_cast<std::size_t>(body)][static_cast<std::size_t>(k)] =
                data->xipos[3 * body + k] - data->xpos[3 * chassis + k];
        }
        total.mass_kg += model.body_mass[body];
        for (std::size_t k = 0; k < 3; ++k) {
            moment[k] += model.body_mass[body] * at[static_cast<std::size_t>(body)][k];
        }
    }
    const Vec3 centre = {moment[0] / total.mass_kg, moment[1] / total.mass_kg,
                         moment[2] / total.mass_kg};
    for (int body = 1; body < model.nbody; ++body) {
        Vec3 r{};
        for (std::size_t k = 0; k < 3; ++k) {
            r[k] = at[static_cast<std::size_t>(body)][k] - centre[k];
        }
        const double square = r[0] * r[0] + r[1] * r[1] + r[2] * r[2];
        const mjtNum* axes = data->ximat + 9 * body;
        for (std::size_t row = 0; row < 3; ++row) {
            for (std::size_t column = 0; column < 3; ++column) {
                double value = model.body_mass[body] *
                               ((row == column ? square : 0.0) - r[row] * r[column]);
                for (std::size_t k = 0; k < 3; ++k) {
                    value += axes[3 * row + k] * model.body_inertia[3 * body + static_cast<int>(k)] *
                             axes[3 * column + k];
                }
                total.inertia[3 * row + column] += value;
            }
        }
    }
    total.centre_m = ninelives::to_repo(centre);
    return total;
}

void the_model_holds_the_drawn_mass_inertia_and_frictions(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    for (int pick = 0; pick < 3; ++pick) {
        const DrawnCar car = drawn_car(pick);
        sim.reset(kHigh, car);

        const Weighed weighed = weigh(sim);
        check::near(weighed.mass_kg, car.mass_kg, 1e-6, "mass_kg");
        for (std::size_t k = 0; k < 3; ++k) {
            check::near(weighed.centre_m[k], car.center_of_mass_m[k], 1e-6, "centre of mass");
        }
        // Roll, pitch, yaw on MuJoCo's x, y, z, and nothing off the diagonal.
        const std::array<double, 9> wanted = {car.inertia_kg_m2[0], 0, 0,
                                              0, car.inertia_kg_m2[2], 0,
                                              0, 0, car.inertia_kg_m2[1]};
        for (std::size_t i = 0; i < 9; ++i) {
            check::near(weighed.inertia[i], wanted[i], 1e-3, "inertia");
        }

        const mjModel& model = sim.model().mujoco();
        for (const auto& wheel : sim.model().ids().wheels) {
            check::near(model.geom_friction[3 * wheel.tyre_geom], car.friction_slip, 1e-6, "grip");
        }
        for (const int geom : {sim.model().ids().ground_geom, sim.model().ids().roof_geom}) {
            check::near(model.geom_friction[3 * geom], car.ground_friction, 1e-6, "friction");
        }

        const DrawnCar read = sim.current_car();
        check::near(read.mass_kg, car.mass_kg, 1e-3, "current_car mass");
        for (std::size_t k = 0; k < 3; ++k) {
            check::near(read.center_of_mass_m[k], car.center_of_mass_m[k], 1e-6, "current_car com");
            check::near(read.inertia_kg_m2[k], car.inertia_kg_m2[k], 1e-2, "current_car inertia");
        }
    }
}

void every_nozzle_pushes_with_its_drawn_force(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    const DrawnCar car = drawn_car(1);
    sim.reset(kHigh, car);
    Controls full;
    full.throttles.fill(1.0F);

    check::step_for(sim, 60, full);

    ninelives::RunSample sample;
    sim.sample(sample);
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        const double wanted = car.max_force_n[i] * car.thrust_scale;
        check::near(sample.thrust_n[i], wanted, 1e-3 * wanted, "thrust_n");
    }
}

void a_stuck_nozzle_gives_no_push_and_uses_no_air(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    DrawnCar car = drawn_car(0);
    car.unlimited_air = false;
    car.max_force_n[2] = 0.0F;
    sim.reset(kHigh, car);
    Controls stuck_only;
    stuck_only.throttles[2] = 1.0F;

    check::step_for(sim, 60, stuck_only);

    ninelives::RunSample sample;
    sim.sample(sample);
    check::that(sample.thrust_n[2] == 0.0, "the stuck nozzle pushes");
    check::that(sim.tank().air_used_kg() == 0.0F, "the stuck nozzle used air");
    check::that(sim.valves().effective()[2] > 0.99F, "its valve still follows the command");

    Controls healthy;
    healthy.throttles[3] = 1.0F;
    check::step_for(sim, 10, healthy);
    sim.sample(sample);
    check::that(sample.thrust_n[3] > 0.0, "a healthy nozzle gives no push");
    check::that(sim.tank().air_used_kg() > 0.0F, "a healthy nozzle used no air");
}

void a_drawn_tank_and_valve_lag_are_used(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    DrawnCar car = drawn_car(0);
    car.unlimited_air = false;
    car.valve_time_constant_s = 0.5F;
    sim.reset(kHigh, car);
    check::near(sim.tank().air_kg(), car.tank_capacity_kg, 1e-3, "full tank");

    Controls full;
    full.throttles[0] = 1.0F;
    sim.step(full);

    check::that(sim.valves().effective()[0] < 0.05F, "a slow valve opened at once");
}

Controls busy_controls(int step) {
    Controls controls;
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        controls.throttles[i] = (static_cast<std::size_t>(step / 30) + i) % 4 == 0 ? 0.8F : 0.0F;
    }
    controls.pedal = 0.5;
    controls.steer = 0.3;
    return controls;
}

void a_car_that_turns_plain_again_flies_like_one_that_never_changed(const std::string& repo) {
    const Pose drop{.position_m = {0.0, 3.0, 0.0},
                    .rotation_xyzw = {std::sin(0.6), 0.0, 0.0, std::cos(0.6)},
                    .linear_velocity_m_s = {4.0, 0.0, 1.0},
                    .angular_velocity_rad_s = {0.5, 0.2, 0.3}};
    Simulator reused(check::repo_setup(repo));
    Simulator fresh(check::repo_setup(repo));
    reused.reset(drop, drawn_car(2));
    for (int step = 0; step < 300; ++step) {
        reused.step(busy_controls(step));
    }

    reused.reset(drop, std::nullopt);
    fresh.reset(drop);

    for (int step = 0; step < 600; ++step) {
        reused.step(busy_controls(step));
        fresh.step(busy_controls(step));
        check::that(reused.qpos() == fresh.qpos(), "step " + std::to_string(step) + " differs");
    }
}

// Where the centre of mass is, from the chassis origin and attitude.
Vec3 centre_of(const Pose& pose, const std::array<float, 3>& com) {
    const auto& q = pose.rotation_xyzw;
    const Vec3 v = {com[0], com[1], com[2]};
    const Vec3 t = {2.0 * (q[1] * v[2] - q[2] * v[1]), 2.0 * (q[2] * v[0] - q[0] * v[2]),
                    2.0 * (q[0] * v[1] - q[1] * v[0])};
    return {pose.position_m[0] + v[0] + q[3] * t[0] + q[1] * t[2] - q[2] * t[1],
            pose.position_m[1] + v[1] + q[3] * t[1] + q[2] * t[0] - q[0] * t[2],
            pose.position_m[2] + v[2] + q[3] * t[2] + q[0] * t[1] - q[1] * t[0]};
}

// With no air, a falling car's centre of mass follows a parabola however it spins, and
// the velocity a pose gives and takes is that point's.
void velocities_are_those_of_the_drawn_centre_of_mass(const std::string& repo) {
    Simulator sim(check::no_air(repo));
    DrawnCar car = drawn_car(0);
    car.center_of_mass_m = {0.1F, 0.0F, 0.0F};
    const Pose start{.position_m = {0.0, 18.0, 0.0},
                     .linear_velocity_m_s = {2.0, 3.0, 0.0},
                     .angular_velocity_rad_s = {0.0, 0.0, 3.0}};
    sim.reset(start, car);
    const Vec3 from = centre_of(sim.pose(), car.center_of_mass_m);
    for (std::size_t k = 0; k < 3; ++k) {
        check::near(sim.pose().linear_velocity_m_s[k], start.linear_velocity_m_s[k], 1e-9,
                    "placed velocity");
    }

    constexpr int kSteps = 60;
    check::step_for(sim, kSteps);

    const double t = kSteps / 120.0;
    const Vec3 to = centre_of(sim.pose(), car.center_of_mass_m);
    check::near(to[0], from[0] + 2.0 * t, 0.02, "x of the centre of mass");
    check::near(to[1], from[1] + 3.0 * t - 0.5 * kG * t * t, 0.03, "y of the centre of mass");
    check::near(sim.pose().linear_velocity_m_s[0], 2.0, 0.02, "x speed");
    check::near(sim.pose().linear_velocity_m_s[1], 3.0 - kG * t, 0.02, "y speed");
}

// How far the car slides on its roof in one second.
double roof_slide_m(const std::string& repo, float ground_friction) {
    Simulator sim(check::repo_setup(repo));
    DrawnCar car = drawn_car(0);
    car.ground_friction = ground_friction;
    const Pose on_roof{.position_m = {0.0, 0.56, 0.0},
                       .rotation_xyzw = {1.0, 0.0, 0.0, 0.0},
                       .linear_velocity_m_s = {8.0, 0.0, 0.0}};
    sim.reset(on_roof, car);
    check::step_for(sim, 120);
    return sim.pose().position_m[0];
}

void a_slippery_ground_lets_the_body_slide_further(const std::string& repo) {
    const double slippery = roof_slide_m(repo, 0.3F);
    const double rough = roof_slide_m(repo, 1.2F);

    check::that(slippery > rough + 1.0, "friction 0.3 slid " + std::to_string(slippery) +
                                            " m, 1.2 slid " + std::to_string(rough) + " m");
}

double speed_after_a_launch_m_s(const std::string& repo, float friction_slip) {
    Simulator sim(check::repo_setup(repo));
    DrawnCar car = drawn_car(0);
    car.friction_slip = friction_slip;
    sim.reset({.position_m = {0.0, 0.6, 0.0}}, car);
    check::step_for(sim, 240, {.pedal = 1.0});
    return sim.pose().linear_velocity_m_s[0];
}

void less_grip_means_a_slower_launch(const std::string& repo) {
    const double slick = speed_after_a_launch_m_s(repo, 0.3F);
    const double grippy = speed_after_a_launch_m_s(repo, 1.9F);

    check::that(slick > 0.0 && slick < 0.5 * grippy, "launch speeds " + std::to_string(slick) +
                                                         " and " + std::to_string(grippy));
}

void an_impossible_car_is_refused_and_the_old_one_kept(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    const DrawnCar good = drawn_car(1);
    sim.reset(kHigh, good);

    DrawnCar too_light = good;
    too_light.mass_kg = 50.0F;
    check::throws([&] { sim.reset(kHigh, too_light); }, "outweigh");
    DrawnCar flat = good;
    flat.inertia_kg_m2 = {5.0F, 3000.0F, 3000.0F};
    check::throws([&] { sim.reset(kHigh, flat); }, "inertia");
    DrawnCar slick = good;
    slick.friction_slip = 0.0F;
    check::throws([&] { sim.reset(kHigh, slick); }, "friction_slip");
    DrawnCar pulling = good;
    pulling.max_force_n[0] = -1.0F;
    check::throws([&] { sim.reset(kHigh, pulling); }, "max_force_n");

    check::near(weigh(sim).mass_kg, good.mass_kg, 1e-6, "mass after refusals");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"mass, inertia and friction", the_model_holds_the_drawn_mass_inertia_and_frictions},
         {"nozzle forces", every_nozzle_pushes_with_its_drawn_force},
         {"stuck nozzle", a_stuck_nozzle_gives_no_push_and_uses_no_air},
         {"tank and valve lag", a_drawn_tank_and_valve_lag_are_used},
         {"plain again", a_car_that_turns_plain_again_flies_like_one_that_never_changed},
         {"centre of mass velocity", velocities_are_those_of_the_drawn_centre_of_mass},
         {"ground friction", a_slippery_ground_lets_the_body_slide_further},
         {"tyre grip", less_grip_means_a_slower_launch},
         {"impossible car", an_impossible_car_is_refused_and_the_old_one_kept}});
}

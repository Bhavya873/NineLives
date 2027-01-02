// Drive, brake, steering and tyre grip.
#include <algorithm>
#include <cmath>
#include <limits>
#include <numbers>
#include <string>
#include <vector>

#include "check.hpp"

namespace {

using check::step_for;
using ninelives::Controls;
using ninelives::GripPatch;
using ninelives::Simulator;

constexpr double kGravity = 9.81;
constexpr double kPatchGrip = 0.3;
// The current car's friction_slip (configs/vehicle.toml).
constexpr double kTyreGrip = 1.9;
constexpr double kWheelRadius = 0.34;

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

// Long enough to brake on, reaching from z = near_z_m over 10 m towards +Z (the car's right).
GripPatch slippery_strip(double near_z_m) {
    return {.pos_m = {-10.0, 0.0, near_z_m + 5.0},
            .length_m = 200.0,
            .width_m = 10.0,
            .grip = kPatchGrip};
}

// Settles the car, then sets it rolling at `speed_m_s` with `patches` on the ground.
void roll_over(Simulator& sim, double speed_m_s, const std::vector<GripPatch>& patches) {
    step_for(sim, 120);
    sim.reset({.position_m = sim.pose().position_m,
               .linear_velocity_m_s = {speed_m_s, 0.0, 0.0},
               .wheel_spin_rad_s = speed_m_s / kWheelRadius},
              std::nullopt, {}, patches);
}

double tyre_friction(const Simulator& sim, std::size_t wheel) {
    return sim.model().mujoco().geom_friction[3 * sim.model().ids().wheels[wheel].tyre_geom];
}

struct TyreContact {
    // The sliding friction MuJoCo gave the contact.
    double friction;
    double normal_n;
    double sliding_n;
};

std::vector<TyreContact> tyre_contacts(const Simulator& sim, std::size_t wheel) {
    const mjData& data = sim.mujoco_data();
    const int tyre = sim.model().ids().wheels[wheel].tyre_geom;
    std::vector<TyreContact> found;
    for (int i = 0; i < data.ncon; ++i) {
        const mjContact& contact = data.contact[i];
        if (contact.geom[0] != tyre && contact.geom[1] != tyre) {
            continue;
        }
        std::array<mjtNum, 6> force{};
        mj_contactForce(&sim.model().mujoco(), &data, i, force.data());
        found.push_back({contact.friction[0], force[0], std::hypot(force[1], force[2])});
    }
    return found;
}

// With every wheel locked on a patch the car slows at grip * g, whatever each wheel
// carries: from 10 to 2 m/s that is (100 - 4) / (2 * 0.3 * 9.81) = 16.31 m. The ground
// plane under the patch has a friction of 1 and adds nothing.
void a_patch_gives_its_grip_and_no_more(const std::string& repo) {
    Simulator sim(check::no_air(repo));
    roll_over(sim, 12.0, {slippery_strip(-5.0)});
    const Controls brake{.pedal = -1.0};
    while (speed_x(sim) > 10.0) {
        sim.step(brake);
    }
    const double from_m_s = speed_x(sim);
    const double from_m = sim.pose().position_m[0];
    while (speed_x(sim) > 2.0) {
        sim.step(brake);
        for (std::size_t wheel = 0; wheel < ninelives::kWheelCount; ++wheel) {
            for (const TyreContact& contact : tyre_contacts(sim, wheel)) {
                check::near(contact.friction, kPatchGrip, 0.0, "contact friction");
            }
        }
    }
    const double to_m_s = speed_x(sim);
    const double expected_m =
        (from_m_s * from_m_s - to_m_s * to_m_s) / (2.0 * kPatchGrip * kGravity);
    check::near(sim.pose().position_m[0] - from_m, expected_m, 0.02 * expected_m,
                "braking distance");
    check::near(expected_m, 16.31, 0.5, "hand-worked distance");
}

// Braking with one side on a patch: that side's tyres push back no harder than the patch
// lets them, the other side's do, and the car starts to turn towards the side with grip.
// Positive yaw about +Y turns left, towards -Z. Only the first 1/6 s is judged: MuJoCo's
// tyres have no slip angle, so the tyres still rolling soon hold the car straight.
void each_side_of_a_split_road_grips_its_own(const std::string& repo) {
    struct Side {
        double near_z_m;
        std::array<std::size_t, 2> slippery;
        std::array<std::size_t, 2> grippy;
        double turn;
    };
    // Wheels are fl, fr, rl, rr.
    for (const Side& side : {Side{-10.0, {0, 2}, {1, 3}, -1.0}, Side{0.0, {1, 3}, {0, 2}, 1.0}}) {
        Simulator sim(check::no_air(repo));
        roll_over(sim, 20.0, {slippery_strip(side.near_z_m)});
        double most_grippy_share = 0.0;
        for (int step = 0; step < 20; ++step) {
            sim.step({.pedal = -1.0});
            for (const std::size_t wheel : side.slippery) {
                for (const TyreContact& contact : tyre_contacts(sim, wheel)) {
                    check::that(contact.sliding_n <= 1.001 * kPatchGrip * contact.normal_n,
                                "a tyre on the patch pushed past its grip");
                }
            }
            for (const std::size_t wheel : side.grippy) {
                for (const TyreContact& contact : tyre_contacts(sim, wheel)) {
                    check::near(contact.friction, kTyreGrip, 1e-6, "grip off the patch");
                    if (contact.normal_n > 0.0) {
                        most_grippy_share =
                            std::max(most_grippy_share, contact.sliding_n / contact.normal_n);
                    }
                }
            }
        }
        check::that(most_grippy_share > 2.0 * kPatchGrip,
                    "the side off the patch used " + std::to_string(most_grippy_share));
        const double yaw_rad_s = sim.car_state().angular_velocity_body_rad_s[1];
        check::that(side.turn * yaw_rad_s > 0.05, "yaw rate " + std::to_string(yaw_rad_s));
    }
}

// A patch under the whole car is a car with tyres of that grip, to the last bit.
void a_patch_everywhere_drives_as_tyres_of_its_grip(const std::string& repo) {
    auto slippery_tyres = check::repo_setup(repo);
    slippery_tyres.vehicle_toml = check::replaced(
        slippery_tyres.vehicle_toml, "friction_slip = 1.9", "friction_slip = 0.5");
    Simulator on_patch(check::repo_setup(repo));
    Simulator on_tyres(slippery_tyres);
    GripPatch everywhere = slippery_strip(-5.0);
    everywhere.grip = 0.5;
    step_for(on_patch, 120);
    const ninelives::Pose rolling{.position_m = on_patch.pose().position_m,
                                  .linear_velocity_m_s = {20.0, 0.0, 0.0},
                                  .wheel_spin_rad_s = 20.0 / kWheelRadius};
    on_patch.reset(rolling, std::nullopt, {}, std::vector{everywhere});
    on_tyres.reset(rolling);

    for (const double pedal : {1.0, -1.0}) {
        for (int step = 0; step < 60; ++step) {
            on_patch.step({.pedal = pedal, .steer = 0.2});
            on_tyres.step({.pedal = pedal, .steer = 0.2});
        }
        check::that(on_patch.qpos() == on_tyres.qpos(), "the two cars part");
    }
}

// A patch turned 90 degrees runs towards -Z from its start, so one 1 m wide at x = 1.6
// lies under the front wheels only.
void a_turned_patch_lies_along_its_heading(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    const GripPatch across{.pos_m = {1.6, 0.0, 5.0},
                           .yaw_rad = std::numbers::pi / 2.0,
                           .length_m = 10.0,
                           .width_m = 1.0,
                           .grip = kPatchGrip};
    roll_over(sim, 0.0, {across});

    for (std::size_t wheel = 0; wheel < ninelives::kWheelCount; ++wheel) {
        const double expected = wheel < 2 ? kPatchGrip : kTyreGrip;
        check::near(tyre_friction(sim, wheel), expected, 1e-6, "grip " + std::to_string(wheel));
    }
}

// The engine pushes no harder than the patch lets the tyres.
void the_engine_grips_no_more_than_the_patch(const std::string& repo) {
    Simulator sim(check::no_air(repo));
    roll_over(sim, 0.0, {slippery_strip(-5.0)});

    step_for(sim, 240, {.pedal = 1.0});

    // At most 0.3 g for 2 s; the engine alone would give far more.
    check::that(speed_x(sim) <= 2.0 * kPatchGrip * kGravity + 0.05,
                "speed " + std::to_string(speed_x(sim)));
    check::that(speed_x(sim) > kPatchGrip * kGravity, "speed " + std::to_string(speed_x(sim)));
}

void a_car_placed_without_patches_has_its_own_grip_again(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    roll_over(sim, 0.0, {slippery_strip(-5.0)});
    check::near(tyre_friction(sim, 0), kPatchGrip, 0.0, "grip on the patch");
    check::near(sim.current_car().friction_slip, kTyreGrip, 1e-6, "the car's own grip");
    const ninelives::Pose rest = sim.pose();

    // Back to the start keeps the patches; a new course does not.
    sim.reset(rest);
    check::near(tyre_friction(sim, 0), kPatchGrip, 0.0, "grip after going back");
    sim.reset(rest, std::nullopt);

    for (std::size_t wheel = 0; wheel < ninelives::kWheelCount; ++wheel) {
        check::near(tyre_friction(sim, wheel), kTyreGrip, 1e-6, "grip " + std::to_string(wheel));
    }
}

void a_patch_with_no_size_or_grip_is_refused(const std::string& repo) {
    Simulator sim(check::repo_setup(repo));
    const ninelives::Pose rest = sim.pose();
    GripPatch no_grip = slippery_strip(-5.0);
    no_grip.grip = 0.0;
    GripPatch no_width = slippery_strip(-5.0);
    no_width.width_m = 0.0;
    GripPatch nowhere = slippery_strip(-5.0);
    nowhere.pos_m[0] = std::numeric_limits<double>::quiet_NaN();

    for (const GripPatch& bad : {no_grip, no_width, nowhere}) {
        check::throws([&] { sim.reset(rest, std::nullopt, {}, std::vector{bad}); }, "patch_0");
    }
    check::near(tyre_friction(sim, 0), kTyreGrip, 1e-6, "grip after refusals");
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
         {"wheels do not count upside down", wheels_do_not_count_upside_down},
         {"a patch gives its grip and no more", a_patch_gives_its_grip_and_no_more},
         {"each side of a split road grips its own", each_side_of_a_split_road_grips_its_own},
         {"a patch everywhere drives as tyres of its grip",
          a_patch_everywhere_drives_as_tyres_of_its_grip},
         {"a turned patch lies along its heading", a_turned_patch_lies_along_its_heading},
         {"the engine grips no more than the patch", the_engine_grips_no_more_than_the_patch},
         {"a car placed without patches has its own grip again",
          a_car_placed_without_patches_has_its_own_grip_again},
         {"a patch with no size or grip is refused", a_patch_with_no_size_or_grip_is_refused}});
}

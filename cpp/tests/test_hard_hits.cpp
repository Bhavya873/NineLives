// Fixed solids in the world: the car's wheels and tyre rule see them, the test shapes are
// what they claim, and a hit that used to fail now passes (docs/research/hard-hits.md).
#include <algorithm>
#include <cmath>
#include <numbers>
#include <string>

#include "check.hpp"
#include "run.hpp"

namespace {

using check::no_air;
using check::step_for;
using ninelives::Box;
using ninelives::Hull;
using ninelives::Simulator;
using ninelives::Vec3;

double radians(double degrees) { return degrees * std::numbers::pi / 180.0; }

// The torque the tyre roll correction puts on the chassis in the latest step: with no air
// nothing else is applied there.
Vec3 correction_n_m(const Simulator& sim) {
    const mjtNum* applied =
        sim.mujoco_data().xfrc_applied + 6 * sim.model().ids().chassis_body + 3;
    return ninelives::to_repo({applied[0], applied[1], applied[2]});
}

void wall_0_3_square_at_100(const std::string& repo) {
    const auto hits = hard_hits::hits(hard_hits::kSpeedsMS);
    const auto hit = std::find_if(hits.begin(), hits.end(), [](const hard_hits::Hit& h) {
        return h.obstacle.name == "wall_0.3" && h.attitude.name == "square" &&
               h.speed_m_s == 100.0;
    });
    check::that(hit != hits.end(), "the list no longer holds the 0.3 m wall at 100 m/s");

    auto setup = no_air(repo);
    const auto shipped = hard_hits::run_hit(setup, *hit, hard_hits::Form::built);
    check::that(shipped.failed_offsets == 0, "the car no longer bounces off the wall");
    check::that(!shipped.worst.passed_through && shipped.worst.overlap_m < 0.3,
                "the car goes into the wall");

    setup.scene.contact.speculative = false;
    const auto before = hard_hits::run_hit(setup, *hit, hard_hits::Form::built);
    check::that(before.worst.passed_through,
                "without speculative contacts the car no longer goes through: the case "
                "proves nothing");
}

// A table top tilted `degrees` about the car's forward axis, its face through `at`.
Box slope_through(const Vec3& at, double degrees) {
    const double angle = radians(degrees);
    Box box;
    box.half_size_m = {20.0, 1.0, 20.0};
    box.centre_m = {at[0], at[1] - std::cos(angle), at[2] - std::sin(angle)};
    box.rotation_xyzw = {std::sin(0.5 * angle), 0.0, 0.0, std::cos(0.5 * angle)};
    return box;
}

void wheels_on_a_slope(const std::string& repo) {
    constexpr double kDegrees = 10.0;
    const double angle = radians(kDegrees);
    const Vec3 face = {0.0, 8.0, 0.0};
    const Vec3 normal = {0.0, std::cos(angle), std::sin(angle)};
    auto setup = no_air(repo);
    setup.scene.solids = {slope_through(face, kDegrees)};
    Simulator sim(setup);
    sim.reset({.position_m = {0.0, face[1] + 0.62 * normal[1], 0.62 * normal[2]},
               .rotation_xyzw = {std::sin(0.5 * angle), 0.0, 0.0, std::cos(0.5 * angle)}});
    step_for(sim, 240);

    for (const bool touching : sim.sensors().wheel_contact) {
        check::that(touching, "a wheel resting on a solid does not report contact");
    }
    // The tyres hold the car with m g sin(angle) up the slope, `height` under its centre of
    // mass; the correction takes back 0.9 of that roll.
    const Vec3 at = sim.pose().position_m;
    const double height_m =
        (at[1] - face[1]) * normal[1] + (at[2] - face[2]) * normal[2];
    const double expected_n_m = -0.9 * height_m * 1800.0 * 9.81 * std::sin(angle);
    const Vec3 torque = correction_n_m(sim);
    check::near(torque[0], expected_n_m, 0.05 * std::abs(expected_n_m), "roll torque (N m)");
    check::near(std::hypot(torque[1], torque[2]), 0.0, 0.05 * std::abs(expected_n_m),
                "torque about the other axes (N m)");
}

// Sideways into a ledge that only the tyres reach: the push lies along their axles, but it
// is not grip.
void a_push_from_a_wall_is_not_grip(const std::string& repo) {
    constexpr double kHeightM = 5.0;
    // The lower body's underside is 0.45 m below the centre of mass, the tyres' 0.64 m.
    const double ledge_top_m = kHeightM - 0.5;
    auto setup = no_air(repo);
    // Named: GCC 13 crashes on the box written inside the list.
    const Box ledge{.centre_m = {0.0, ledge_top_m - 0.5, 2.0}, .half_size_m = {5.0, 0.5, 1.0}};
    setup.scene.solids = {ledge};
    Simulator sim(setup);
    sim.reset({.position_m = {0.0, kHeightM, 0.0}, .linear_velocity_m_s = {0.0, 0.0, 2.0}});

    double most_push_m_s = 0.0;
    double most_torque_n_m = 0.0;
    bool touched = false;
    for (int tick = 0; tick < 12; ++tick) {
        sim.step({});
        for (const bool touching : sim.sensors().wheel_contact) {
            touched |= touching;
        }
        most_push_m_s = std::max(most_push_m_s, 2.0 - sim.pose().linear_velocity_m_s[2]);
        const Vec3 torque = correction_n_m(sim);
        most_torque_n_m =
            std::max(most_torque_n_m, std::hypot(torque[0], torque[1], torque[2]));
    }
    check::that(touched && most_push_m_s > 1.0, "the ledge did not stop the tyres");
    // Were the 3,600 N s push counted as grip, the torque would be thousands of N m.
    check::near(most_torque_n_m, 0.0, 100.0, "roll torque from a wall push (N m)");
}

// Heights worked out by hand from the two flat triangles of each quad, split from
// (x1, z = 0) to (x0, z = 2): the profile is 0.4 m high at x = 2 and 1.2 m at x = 4, along
// z = 2. One hull over the second quad would stand at 0.9 at (3.5, 1.5), not 0.7.
void a_kicker_has_flat_faces(const std::string& repo) {
    auto setup = no_air(repo);
    setup.scene.solids = hard_hits::twisted_prisms({{0.0, 0.0}, {2.0, 0.0}, {4.0, 0.0}}, 0.0,
                                                   {{0.0, 0.0}, {2.0, 0.4}, {4.0, 1.2}}, 2.0);
    Simulator sim(setup);
    sim.reset({.position_m = {-50.0, 1.0, 0.0}});
    const mjModel& model = sim.model().mujoco();
    struct Point {
        double x_m;
        double z_m;
        double height_m;
    };
    for (const Point point : {Point{0.5, 0.5, 0.0}, Point{1.5, 1.5, 0.2},
                              Point{2.5, 0.5, 0.1}, Point{3.5, 1.5, 0.7}}) {
        const Vec3 from = ninelives::to_mujoco({point.x_m, 10.0, point.z_m});
        const Vec3 down = {0.0, 0.0, -1.0};
        int geom = -1;
        const mjtNum distance =
            mj_ray(&model, &sim.mujoco_data(), from.data(), down.data(), nullptr, 1,
                   sim.model().ids().chassis_body, &geom, nullptr);
        check::near(10.0 - distance, point.height_m, 1e-6,
                    "height at x = " + std::to_string(point.x_m) +
                        ", z = " + std::to_string(point.z_m));
    }
}

// The pass-through rule's ray: a path that jumps a thin solid still counts.
void a_path_through_a_thin_solid_is_seen(const std::string& repo) {
    const Box box{.centre_m = {0.05, 1.0, 0.0}, .half_size_m = {0.05, 1.0, 1.0}};
    Hull hull;
    for (const double x : {5.0, 5.1}) {
        for (const double y : {0.0, 2.0}) {
            for (const double z : {-1.0, 1.0}) {
                hull.points_m.push_back({x, y, z});
            }
        }
    }
    auto setup = no_air(repo);
    setup.scene.solids = {box, hull};
    Simulator sim(setup);
    const mjModel& model = sim.model().mujoco();
    for (const auto& [name, start_m] : {std::pair{"solid_0", 0.0}, {"solid_1", 5.0}}) {
        const int geom = mj_name2id(&model, mjOBJ_GEOM, name);
        const Vec3 before = ninelives::to_mujoco({start_m - 1.0, 1.0, 0.0});
        const Vec3 beyond = ninelives::to_mujoco({start_m + 1.0, 1.0, 0.0});
        const Vec3 short_of = ninelives::to_mujoco({start_m - 0.5, 1.0, 0.0});
        check::that(hard_hits::enters(model, sim.mujoco_data(), geom, before.data(),
                                      beyond.data()),
                    std::string(name) + ": a path across it was missed");
        check::that(!hard_hits::enters(model, sim.mujoco_data(), geom, before.data(),
                                       short_of.data()),
                    std::string(name) + ": a path short of it was counted");
    }
}

// A recording must give the body's and roof's contacts the distances the batch row does.
void check_same_distances(
    const Simulator& sim,
    const std::array<ninelives::BodyContact, ninelives::kMaxBodyContacts>& contacts,
    std::size_t count) {
    ninelives::RunSample sample;
    sim.sample(sample);
    std::size_t body = 0;
    for (std::size_t i = 0; i < sample.contact_count; ++i) {
        const ninelives::GroundContact& recorded = sample.contacts[i];
        if (recorded.part != ninelives::CarPart::body &&
            recorded.part != ninelives::CarPart::roof) {
            continue;
        }
        check::that(body < count, "the recording holds more body contacts than the row");
        check::near(recorded.distance_m, contacts[body].distance_m, 0.0,
                    "recorded contact distance (m)");
        ++body;
    }
    check::that(body == count, "the recording holds fewer body contacts than the row");
}

// Roof first at 8.8 m/s. A speculative contact pushes while the surfaces are still apart;
// the crash rules read the arrival speed on the first touching step, so it must be one.
// The car flies along +X, so a normal leaning that way reads its forward speed as rebound.
void no_rebound_normal_leans_forward(const std::string&) {
    auto list = hard_hits::hits(hard_hits::kSpeedsMS);
    const auto pieces = hard_hits::piece_hits();
    list.insert(list.end(), pieces.begin(), pieces.end());
    for (const hard_hits::Hit& hit : list) {
        for (const Vec3& normal : hit.obstacle.slope_normals) {
            check::that(normal[0] <= 1e-9, hit.obstacle.name + " has a normal leaning forward");
        }
    }
}

void a_speculative_hit_counts_as_touching(const std::string& repo) {
    Simulator sim(no_air(repo));
    sim.reset({.position_m = {0.0, 1.3, 0.0},
               .rotation_xyzw = {1.0, 0.0, 0.0, 0.0},
               .linear_velocity_m_s = {0.0, -8.0, 0.0}});
    std::array<ninelives::BodyContact, ninelives::kMaxBodyContacts> contacts{};
    for (int tick = 0; tick < 60; ++tick) {
        const double arriving_m_s = -sim.pose().linear_velocity_m_s[1];
        sim.step({});
        const std::size_t count = sim.body_contacts(contacts);
        check_same_distances(sim, contacts, count);
        const bool touching = std::any_of(
            contacts.begin(), contacts.begin() + static_cast<std::ptrdiff_t>(count),
            [](const ninelives::BodyContact& c) { return c.distance_m <= 0.005; });
        const bool slowed = arriving_m_s + sim.pose().linear_velocity_m_s[1] > 1.0;
        if (slowed) {
            check::that(touching, "the roof was slowed by a contact that is not touching");
            check::that(arriving_m_s > 8.0, "the arrival speed was already spent");
            return;
        }
    }
    check::that(false, "the roof never hit the ground");
}

void a_solid_with_no_volume_is_refused(const std::string& repo) {
    auto setup = no_air(repo);
    setup.scene.solids = {Box{.half_size_m = {1.0, 0.0, 1.0}}};
    check::throws([&] { const Simulator refused(setup); }, "solid_0: a box");
    setup.scene.solids = {Hull{{{0.0, 0.0, 0.0}, {1.0, 0.0, 0.0}, {0.0, 1.0, 0.0}}}};
    check::throws([&] { const Simulator refused(setup); }, "at least four");
    // Four points in one plane.
    setup.scene.solids = {
        Hull{{{0.0, 0.0, 0.0}, {1.0, 0.0, 0.0}, {0.0, 0.0, 1.0}, {1.0, 0.0, 1.0}}}};
    check::throws([&] { const Simulator refused(setup); }, "MuJoCo could not build");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"a 0.3 m wall at 100 m/s is a bounce, not a pass through", wall_0_3_square_at_100},
         {"wheels on a slope touch and get the roll correction", wheels_on_a_slope},
         {"a push from a wall is not grip", a_push_from_a_wall_is_not_grip},
         {"a kicker has flat faces", a_kicker_has_flat_faces},
         {"a path through a thin solid is seen", a_path_through_a_thin_solid_is_seen},
         {"no rebound normal leans forward", no_rebound_normal_leans_forward},
         {"a speculative hit counts as touching", a_speculative_hit_counts_as_touching},
         {"a solid with no volume is refused", a_solid_with_no_volume_is_refused}});
}

#include "run.hpp"

#include <algorithm>
#include <cmath>
#include <limits>
#include <numbers>
#include <vector>

#include "energy.hpp"
#include "ninelives/error.hpp"

namespace hard_hits {
namespace {

using ninelives::Error;
using ninelives::Pose;
using ninelives::Quat;
using ninelives::Simulator;

constexpr double kTickS = 1.0 / 120.0;
// How long a hit is watched after the car first touches.
constexpr double kWatchS = 0.5;
// The car starts at least this far short of touching.
constexpr double kStartGapM = 0.3;
// How far a skimming car's lowest point is above the ground.
constexpr double kClearanceM = 0.02;
// Where the search for the first touch begins, and how close counts as touching.
constexpr double kSearchFromM = -30.0;
constexpr double kTouchingM = 1e-4;
// Each step moves by the clearance left, so a car gliding 1 mm over a face that does not
// rise along its path takes thousands of them to reach the next face.
constexpr int kSearchSteps = 100'000;
// Deeper than any car geom is thick.
constexpr double kDistanceReachM = 50.0;

double dot(const Vec3& a, const Vec3& b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

Quat multiply(const Quat& a, const Quat& b) {
    return {a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
            a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
            a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
            a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2]};
}

// Yaw about up, then pitch about the car's right, then roll about its nose.
Quat rotation(const Attitude& attitude) {
    const auto about = [](std::size_t axis, double degrees) {
        const double half = 0.5 * degrees * std::numbers::pi / 180.0;
        Quat q{0.0, 0.0, 0.0, std::cos(half)};
        q[axis] = std::sin(half);
        return q;
    };
    return multiply(multiply(about(1, attitude.yaw_deg), about(2, attitude.pitch_deg)),
                    about(0, attitude.roll_deg));
}

struct Geoms {
    std::vector<int> car;
    std::vector<int> obstacle;
};

Geoms collision_geoms(const Simulator& sim) {
    const mjModel& model = sim.model().mujoco();
    Geoms geoms;
    for (int geom = 0; geom < model.ngeom; ++geom) {
        if (model.geom_bodyid[geom] == 0) {
            if (geom != sim.model().ids().ground_geom) {
                geoms.obstacle.push_back(geom);
            }
        } else if (model.geom_contype[geom] != 0) {
            geoms.car.push_back(geom);
        }
    }
    return geoms;
}

// How far a car geom (a box or a tyre's cylinder) reaches from the origin along the unit
// vector `towards` (MuJoCo axes).
double reach_m(const mjModel& model, const mjData& data, int geom, const Vec3& towards) {
    const mjtNum* at = data.geom_xpos + 3 * geom;
    const mjtNum* axes = data.geom_xmat + 9 * geom;
    const mjtNum* size = model.geom_size + 3 * geom;
    Vec3 local{};
    for (std::size_t column = 0; column < 3; ++column) {
        for (std::size_t row = 0; row < 3; ++row) {
            local[column] += axes[3 * row + column] * towards[row];
        }
    }
    const double centre = at[0] * towards[0] + at[1] * towards[1] + at[2] * towards[2];
    if (model.geom_type[geom] == mjGEOM_BOX) {
        return centre + size[0] * std::abs(local[0]) + size[1] * std::abs(local[1]) +
               size[2] * std::abs(local[2]);
    }
    if (model.geom_type[geom] == mjGEOM_CYLINDER) {
        return centre + size[0] * std::hypot(local[0], local[1]) + size[1] * std::abs(local[2]);
    }
    throw Error("car geom " + std::to_string(geom) + " is neither a box nor a cylinder");
}

// The height of the centre of mass that puts a car of this attitude just off the ground.
double skimming_height_m(Simulator& sim, const Geoms& geoms, const Quat& attitude) {
    constexpr double kHighM = 10.0;
    sim.reset(Pose{.position_m = {kSearchFromM, kHighM, 0.0}, .rotation_xyzw = attitude});
    double lowest_m = kHighM;
    for (const int geom : geoms.car) {
        const double depth =
            reach_m(sim.model().mujoco(), sim.mujoco_data(), geom, {0.0, 0.0, -1.0});
        lowest_m = std::min(lowest_m, -depth);
    }
    return kHighM - lowest_m + kClearanceM;
}

// Where the car first touches the obstacle if it flies straight along +X, and the way the
// obstacle's surface faces there.
struct Touch {
    double x_m;
    Vec3 normal;
};

Touch first_touch(Simulator& sim, const Geoms& geoms, const Pose& pose) {
    energy::Probe probe(sim);
    Pose at = pose;
    at.position_m[0] = kSearchFromM;
    for (int i = 0; i < kSearchSteps; ++i) {
        sim.reset(at);
        probe.measure();
        double nearest_m = kDistanceReachM;
        std::array<mjtNum, 6> closest{};
        for (const int car : geoms.car) {
            for (const int obstacle : geoms.obstacle) {
                std::array<mjtNum, 6> segment{};
                const double distance = mj_geomDistance(&sim.model().mujoco(), &probe.data(),
                                                        car, obstacle, kDistanceReachM,
                                                        segment.data());
                if (distance < nearest_m) {
                    nearest_m = distance;
                    closest = segment;
                }
            }
        }
        if (nearest_m <= kTouchingM) {
            const Vec3 away = {closest[0] - closest[3], closest[1] - closest[4],
                               closest[2] - closest[5]};
            const double length = std::hypot(away[0], away[1], away[2]);
            // Overlapping or coinciding points would give a direction made of rounding.
            if (!(nearest_m > 0.0 && length > 0.0)) {
                throw Error("the search for the first touch went into the obstacle");
            }
            return {at.position_m[0],
                    ninelives::to_repo(
                        {away[0] / length, away[1] / length, away[2] / length})};
        }
        // Stops just short, where the two nearest points still differ.
        at.position_m[0] += nearest_m - 0.5 * kTouchingM;
    }
    throw Error("the car never reaches the obstacle");
}

// The push of the obstacles on the car in the MuJoCo step just taken.
double obstacle_force_n(const Simulator& sim) {
    const mjModel& model = sim.model().mujoco();
    const mjData& data = sim.mujoco_data();
    Vec3 total{};
    for (int i = 0; i < data.ncon; ++i) {
        const mjContact& contact = data.contact[i];
        const bool first_fixed = model.geom_bodyid[contact.geom[0]] == 0;
        const int fixed = first_fixed ? contact.geom[0] : contact.geom[1];
        if (model.geom_bodyid[fixed] != 0 || fixed == sim.model().ids().ground_geom) {
            continue;
        }
        std::array<mjtNum, 6> local{};
        mj_contactForce(&model, &data, i, local.data());
        // The force is on the second geom, so the car's is the opposite when it is first.
        const double sign = first_fixed ? 1.0 : -1.0;
        for (std::size_t k = 0; k < 3; ++k) {
            total[k] += sign * (contact.frame[k] * local[0] + contact.frame[3 + k] * local[1] +
                                contact.frame[6 + k] * local[2]);
        }
    }
    return std::hypot(total[0], total[1], total[2]);
}

// Watches one throw, from a start pose, and fills an Outcome.
class Watch {
public:
    Watch(Simulator& sim, const Geoms& geoms, const Obstacle& obstacle,
          const std::vector<Vec3>& normals, const energy::Springs& springs, const Pose& start)
        : sim_(sim),
          geoms_(geoms),
          obstacle_(obstacle),
          normals_(normals),
          springs_(springs),
          probe_(sim) {
        sim_.reset(start);
        const energy::State state = probe_.measure();
        start_energy_j_ = state.energy_j + energy::springs_j(sim_, springs_);
        const double speed = std::sqrt(dot(start.linear_velocity_m_s, start.linear_velocity_m_s));
        const mjModel& model = sim_.model().mujoco();
        mass_kg_ = model.body_subtreemass[sim_.model().ids().chassis_body];
        momentum_n_s_ = state.momentum_n_s;
        spin_rad_s_ = start.angular_velocity_rad_s;
        outcome_.energy_allowance_j =
            energy_allowance_j(mass_kg_, 0.5 * mass_kg_ * speed * speed);
        for (const Vec3& normal : normals_) {
            outcome_.approach_m_s =
                std::max(outcome_.approach_m_s, -dot(start.linear_velocity_m_s, normal));
        }
        remember_centres();
    }

    Outcome run(double duration_s) {
        try {
            const int ticks = static_cast<int>(std::ceil(duration_s / kTickS));
            for (int tick = 0; tick < ticks; ++tick) {
                sim_.step({}, [this] { after_mujoco_step(); });
                after_tick();
            }
        } catch (const Error& error) {
            outcome_.error = error.what();
        }
        return outcome_;
    }

private:
    void after_mujoco_step() {
        const energy::State state = probe_.measure();
        const mjModel& model = sim_.model().mujoco();
        outcome_.correction_work_j +=
            energy::correction_work_j(sim_, spin_rad_s_, model.opt.timestep);
        spin_rad_s_ = sim_.pose().angular_velocity_rad_s;
        const double energy_j = state.energy_j + energy::springs_j(sim_, springs_);
        outcome_.energy_gain_j = std::max(
            outcome_.energy_gain_j, energy_j - outcome_.correction_work_j - start_energy_j_);
        outcome_.peak_force_n = std::max(outcome_.peak_force_n, obstacle_force_n(sim_));
        const Vec3 velocity = {state.momentum_n_s[0] / mass_kg_,
                               state.momentum_n_s[1] / mass_kg_,
                               state.momentum_n_s[2] / mass_kg_};
        outcome_.lift_m_s = std::max(outcome_.lift_m_s, velocity[1]);
        for (const Vec3& normal : normals_) {
            outcome_.rebound_m_s = std::max(outcome_.rebound_m_s, dot(velocity, normal));
        }
        check_geoms();
    }

    void after_tick() {
        const Vec3 now = probe_.measure().momentum_n_s;
        Vec3 force{};
        for (std::size_t i = 0; i < 3; ++i) {
            force[i] = (now[i] - momentum_n_s_[i]) / kTickS;
        }
        force[1] += mass_kg_ * static_cast<double>(ninelives::kGravityMS2);
        momentum_n_s_ = now;
        outcome_.peak_tick_force_n =
            std::max(outcome_.peak_tick_force_n, std::hypot(force[0], force[1], force[2]));
    }

    // Overlap with the obstacle, and whether any part went into or past it.
    void check_geoms() {
        const mjModel& model = sim_.model().mujoco();
        mjData& data = probe_.data();
        for (std::size_t i = 0; i < geoms_.car.size(); ++i) {
            const int car = geoms_.car[i];
            const mjtNum* centre = data.geom_xpos + 3 * car;
            // Below the ground (MuJoCo's up is +Z).
            outcome_.passed_through |= centre[2] < 0.0;
            for (const int solid : geoms_.obstacle) {
                const double distance =
                    mj_geomDistance(&model, &data, car, solid, kTouchingM, nullptr);
                outcome_.overlap_m = std::max(outcome_.overlap_m, -distance);
                outcome_.passed_through |=
                    enters(model, data, solid, centres_[i].data(), centre);
            }
            if (obstacle_.far_face_x_m) {
                outcome_.passed_through |=
                    reach_m(model, data, car, {1.0, 0.0, 0.0}) > *obstacle_.far_face_x_m;
            }
        }
        remember_centres();
    }

    void remember_centres() {
        centres_.clear();
        for (const int car : geoms_.car) {
            const mjtNum* at = probe_.data().geom_xpos + 3 * car;
            centres_.push_back({at[0], at[1], at[2]});
        }
    }

    Simulator& sim_;
    const Geoms& geoms_;
    const Obstacle& obstacle_;
    const std::vector<Vec3>& normals_;
    const energy::Springs& springs_;
    energy::Probe probe_;
    Outcome outcome_;
    double start_energy_j_ = 0.0;
    double mass_kg_ = 0.0;
    Vec3 momentum_n_s_{};
    Vec3 spin_rad_s_{};
    std::vector<std::array<mjtNum, 3>> centres_;
};

void keep_worst(Outcome& worst, const Outcome& next) {
    for (const auto value :
         {&Outcome::peak_force_n, &Outcome::peak_tick_force_n, &Outcome::overlap_m,
          &Outcome::energy_gain_j, &Outcome::energy_allowance_j, &Outcome::approach_m_s,
          &Outcome::rebound_m_s, &Outcome::lift_m_s}) {
        worst.*value = std::max(worst.*value, next.*value);
    }
    if (std::abs(next.correction_work_j) > std::abs(worst.correction_work_j)) {
        worst.correction_work_j = next.correction_work_j;
    }
    worst.passed_through |= next.passed_through;
    if (worst.error.empty()) {
        worst.error = next.error;
    }
}

}  // namespace

std::optional<double> top_speed_m_s(std::span<const Hit> hits,
                                    std::span<const HitResult> results) {
    if (hits.size() != results.size()) {
        throw Error("every hit needs its result");
    }
    double first_failure_m_s = std::numeric_limits<double>::infinity();
    for (std::size_t i = 0; i < hits.size(); ++i) {
        if (results[i].failed_offsets != 0) {
            first_failure_m_s = std::min(first_failure_m_s, hits[i].speed_m_s);
        }
    }
    std::optional<double> top;
    for (const Hit& hit : hits) {
        if (hit.speed_m_s < first_failure_m_s) {
            top = std::max(top.value_or(0.0), hit.speed_m_s);
        }
    }
    return top;
}

bool enters(const mjModel& model, const mjData& data, int geom, const mjtNum* from,
            const mjtNum* to) {
    const std::array<mjtNum, 3> path = {to[0] - from[0], to[1] - from[1], to[2] - from[2]};
    // Ray distances are in lengths of `path`.
    const mjtNum at =
        model.geom_type[geom] == mjGEOM_MESH
            ? mj_rayMesh(&model, &data, geom, from, path.data(), nullptr)
            : mju_rayGeom(data.geom_xpos + 3 * geom, data.geom_xmat + 9 * geom,
                          model.geom_size + 3 * geom, from, path.data(), model.geom_type[geom],
                          nullptr);
    return at >= 0.0 && at <= 1.0;
}

HitResult run_hit(const ninelives::SimulatorSetup& setup, const Hit& hit, Form form) {
    ninelives::SimulatorSetup thrown = setup;
    thrown.scene.solids = hit.obstacle.solids(form);
    Simulator sim(thrown);
    const Geoms geoms = collision_geoms(sim);
    const energy::Springs springs =
        energy::springs_of(ninelives::parse_vehicle_config(setup.vehicle_toml));

    Pose pose{.rotation_xyzw = rotation(hit.attitude),
              .linear_velocity_m_s = {hit.speed_m_s, 0.0, 0.0}};
    pose.position_m[1] = hit.attitude.height_m
                             ? *hit.attitude.height_m
                             : skimming_height_m(sim, geoms, pose.rotation_xyzw);
    pose.position_m[2] = hit.attitude.lateral_m;
    const Touch touch = first_touch(sim, geoms, pose);
    std::vector<Vec3> normals = hit.obstacle.slope_normals;
    normals.push_back(touch.normal);

    HitResult result;
    for (int offset = 0; offset < kStartOffsets; ++offset) {
        const double gap_m =
            kStartGapM + hit.speed_m_s * kTickS * offset / kStartOffsets;
        pose.position_m[0] = touch.x_m - gap_m;
        Watch watch(sim, geoms, hit.obstacle, normals, springs, pose);
        const Outcome outcome =
            watch.run((gap_m + hit.obstacle.last_climb_m) / hit.speed_m_s + kWatchS);
        keep_worst(result.worst, outcome);
        result.failed_offsets += outcome.passes() ? 0 : 1;
    }
    return result;
}

}  // namespace hard_hits

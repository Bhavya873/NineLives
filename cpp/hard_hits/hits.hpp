// The fixed list of hard hits and the rules each must pass. docs/research/hard-hits.md says
// why; the rules were committed before the first results. Every vector is in the repo's
// axes (+X forward, +Y up, +Z right). Each obstacle starts at x = 0 and the car comes
// along +X.
#pragma once

#include <array>
#include <optional>
#include <span>
#include <string>
#include <vector>

#include "ninelives/scene.hpp"

namespace hard_hits {

using ninelives::Solid;
using ninelives::Vec3;

// ---------------------------------------------------------------------------------------
// Pass rules.

// A gain under this share of the arriving kinetic energy changes a speed by under 0.05%.
inline constexpr double kEnergyShare = 1e-3;
// What gravity changes a speed by in one tick.
inline constexpr double kSpeedToleranceMS = 9.81 / 120.0;

// One step of free fall for a car of `mass_kg` (m g^2 dt^2 / 2), plus kEnergyShare.
double energy_allowance_j(double mass_kg, double start_kinetic_j);

// What one hit did. Every number is the largest seen.
struct Outcome {
    // The push of the obstacles on the car in one MuJoCo step.
    double peak_force_n = 0.0;
    // The push of everything but gravity, averaged over a tick, from the momentum change.
    double peak_tick_force_n = 0.0;
    // How deep a car geom was inside an obstacle.
    double overlap_m = 0.0;
    // Energy above the start, after taking away the tyre roll correction's work.
    double energy_gain_j = 0.0;
    double energy_allowance_j = 0.0;
    double correction_work_j = 0.0;
    // Speed into the surfaces met, before the hit.
    double approach_m_s = 0.0;
    // Speed of the centre of mass away from those surfaces.
    double rebound_m_s = 0.0;
    // Upward speed of the centre of mass.
    double lift_m_s = 0.0;
    bool passed_through = false;
    // Why MuJoCo stopped, if it did.
    std::string error;

    bool gained_energy() const { return energy_gain_j > energy_allowance_j; }
    bool threw_back() const { return rebound_m_s > approach_m_s + kSpeedToleranceMS; }
    bool flung_up() const { return lift_m_s > approach_m_s + kSpeedToleranceMS; }
    bool passes() const {
        return error.empty() && !passed_through && !gained_energy() && !threw_back() &&
               !flung_up();
    }
};

// ---------------------------------------------------------------------------------------
// Obstacles.

// Which solids an obstacle is made of: as a course would build it (boxes for walls and
// tables, convex pieces for slopes), or the other way round.
enum class Form { built, swapped };

struct Obstacle {
    std::string name;
    std::vector<Solid> built;
    // The same surfaces from the other kind of solid. A twisted kicker has only pieces.
    std::vector<Solid> swapped;
    // Normals of the sloped surfaces the car can climb on to after it first touches. None
    // leans along +X: the car's own forward speed would count as leaving that surface.
    std::vector<Vec3> slope_normals;
    // A wall's far face: no part of the car may get beyond this x.
    std::optional<double> far_face_x_m;
    // Where the last climb starts. A hit is watched for the time to get there on top of
    // its 0.5 s, so a climb after a flat top is still reached.
    double last_climb_m = 0.0;

    const std::vector<Solid>& solids(Form form) const {
        return form == Form::built ? built : swapped;
    }
};

// A side profile: (distance along, height) points.
using Profile = std::vector<std::array<double, 2>>;

// The game's curved ramp (crates/nl-rules/src/course_build.rs `ramp_profile`): straight
// segments, each steeper than the last, ending at `lip_angle_deg`.
Profile curved_profile(double length_m, double lip_angle_deg);
// One convex piece under each segment of the profile, from z_min_m to z_max_m.
std::vector<Solid> slope_pieces(const Profile& profile, double z_min_m, double z_max_m);
// The same top faces as tilted boxes.
std::vector<Solid> slope_boxes(const Profile& profile, double z_min_m, double z_max_m);
// A twisted surface from the `low` profile along z = z_low_m to the `high` one along
// z = z_high_m: two triangular prisms for each segment, so each face is flat. Both
// profiles need the same distances along.
std::vector<Solid> twisted_prisms(const Profile& low, double z_low_m, const Profile& high,
                                  double z_high_m);

std::vector<Obstacle> obstacles();

// ---------------------------------------------------------------------------------------
// Hits.

struct Attitude {
    std::string name;
    double yaw_deg = 0.0;
    // Positive lifts the nose.
    double pitch_deg = 0.0;
    double roll_deg = 0.0;
    // Where the car's centre of mass crosses the obstacle, sideways.
    double lateral_m = 0.0;
    // Height of the centre of mass. Without one the car skims the ground.
    std::optional<double> height_m = std::nullopt;
};

struct Hit {
    Obstacle obstacle;
    Attitude attitude;
    double speed_m_s;
};

inline constexpr std::array<double, 4> kSpeedsMS = {10.0, 30.0, 60.0, 100.0};
// Speeds between those, run on the shipped settings only. MuJoCo speculates for a geom
// that moves further in a step than it is thin: from about 6 m/s for the roof box, 16 for
// a tyre, 18 for the lower body and 36 for the main body.
inline constexpr std::array<double, 14> kBetweenSpeedsMS = {
    5.0, 15.0, 18.0, 20.0, 25.0, 35.0, 36.0, 38.0, 40.0, 45.0, 50.0, 70.0, 80.0, 90.0};
// Each hit starts from this many places within one tick's travel, because where the steps
// land decides how deep a fast car first goes.
inline constexpr int kStartOffsets = 5;

// The attitudes the course pieces' slopes and kickers are thrown at.
std::vector<Attitude> slope_attitudes();
std::vector<Attitude> kicker_attitudes();

// One obstacle at each attitude and speed.
std::vector<Hit> at_every_speed(const Obstacle& obstacle,
                                const std::vector<Attitude>& attitudes,
                                std::span<const double> speeds_m_s);

// Every obstacle and attitude at each of `speeds_m_s`.
std::vector<Hit> hits(std::span<const double> speeds_m_s);

// ---------------------------------------------------------------------------------------
// The pieces of configs/pieces.json that MuJoCo training may draw, each at the hardest end
// of its ranges. A piece is trained on only if all kStartOffsets starts pass at every
// speed and attitude here (the pit's exit slope stands for ramp_gap). Plates have no
// solids, so they have no hit.

inline constexpr std::array<double, 8> kPieceSpeedsMS = {5.0,  10.0, 15.0, 18.0,
                                                         20.0, 25.0, 30.0, 35.0};

std::vector<Hit> piece_hits();

}  // namespace hard_hits

#include "hits.hpp"

#include <algorithm>
#include <cmath>
#include <numbers>

namespace hard_hits {
namespace {

using ninelives::Box;
using ninelives::Hull;

// Slopes reach this far below the ground, as the game's do.
constexpr double kBaseDepthM = 0.2;
// The game's largest angle between two segments of a curve, and its fewest segments.
constexpr double kMaxKinkDeg = 1.2;
constexpr int kFewestSegments = 6;
// Thick enough that a car never reaches the underside of a tilted box.
constexpr double kSlopeBoxDepthM = 1.0;

double radians(double degrees) { return degrees * std::numbers::pi / 180.0; }

Box box_between(const Vec3& low, const Vec3& high) {
    Box box;
    for (std::size_t i = 0; i < 3; ++i) {
        box.centre_m[i] = 0.5 * (low[i] + high[i]);
        box.half_size_m[i] = 0.5 * (high[i] - low[i]);
    }
    return box;
}

Hull hull_between(const Vec3& low, const Vec3& high) {
    Hull hull;
    for (const double x : {low[0], high[0]}) {
        for (const double y : {low[1], high[1]}) {
            for (const double z : {low[2], high[2]}) {
                hull.points_m.push_back({x, y, z});
            }
        }
    }
    return hull;
}

// The upward unit normal of the triangle a, b, c.
Vec3 up_normal(const Vec3& a, const Vec3& b, const Vec3& c) {
    const Vec3 u = {b[0] - a[0], b[1] - a[1], b[2] - a[2]};
    const Vec3 v = {c[0] - a[0], c[1] - a[1], c[2] - a[2]};
    Vec3 n = {u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]};
    const double length = std::copysign(std::hypot(n[0], n[1], n[2]), n[1]);
    for (double& value : n) {
        value /= length;
    }
    return n;
}

Hull prism(const std::array<Vec3, 3>& top) {
    Hull hull;
    for (const Vec3& point : top) {
        hull.points_m.push_back(point);
        hull.points_m.push_back({point[0], -kBaseDepthM, point[2]});
    }
    return hull;
}

std::vector<Vec3> profile_normals(const Profile& profile) {
    std::vector<Vec3> normals;
    for (std::size_t i = 1; i < profile.size(); ++i) {
        const auto [x0, h0] = profile[i - 1];
        const auto [x1, h1] = profile[i];
        normals.push_back(up_normal({x0, h0, 0.0}, {x1, h1, 0.0}, {x0, h0, 1.0}));
    }
    return normals;
}

Obstacle slope(std::string name, const Profile& profile) {
    constexpr double kHalfWidthM = 4.0;
    return {std::move(name), slope_pieces(profile, -kHalfWidthM, kHalfWidthM),
            slope_boxes(profile, -kHalfWidthM, kHalfWidthM), profile_normals(profile), {}};
}

// A twisted surface as an obstacle, with the normal of each of its faces.
Obstacle twisted(std::string name, const std::vector<Solid>& prisms) {
    std::vector<Vec3> normals;
    for (const Solid& solid : prisms) {
        const std::vector<Vec3>& p = std::get<Hull>(solid).points_m;
        normals.push_back(up_normal(p[0], p[2], p[4]));
    }
    return {std::move(name), prisms, prisms, normals, {}};
}

// Flat ground along z = 0, the profile along z = width_m.
Obstacle kicker(std::string name, const Profile& profile, double width_m) {
    Profile flat = profile;
    for (auto& point : flat) {
        point[1] = 0.0;
    }
    return twisted(std::move(name), twisted_prisms(flat, 0.0, profile, width_m));
}

// An upright block; a wall if it has a far face to stay in front of.
Obstacle block(std::string name, const Vec3& low, const Vec3& high,
               std::optional<double> far_face_x_m) {
    return {std::move(name), {box_between(low, high)}, {hull_between(low, high)}, {},
            far_face_x_m};
}

// The game's pieces below follow crates/nl-rules/src/course_build.rs; their sizes are the
// hardest ends of the ranges in configs/pieces.json.

// Length of a ramp or kicker: the tightest radius (110 m) times the steepest lip (8 deg).
constexpr double kLipDeg = 8.0;
const double kRampLengthM = 110.0 * radians(kLipDeg);

// The corkscrew's low edge is a parabola to 8 deg; its raised edge also banks to 10 deg.
Obstacle corkscrew() {
    constexpr double kWidthM = 3.5;
    constexpr double kBankDeg = 10.0;
    constexpr int kSamples = 16;
    const double length_m = 110.0 * std::tan(radians(kLipDeg));
    Profile low;
    Profile raised;
    for (int sample = 0; sample <= kSamples; ++sample) {
        const double progress = static_cast<double>(sample) / kSamples;
        const double x = progress * length_m;
        const double low_m = length_m * std::tan(radians(kLipDeg)) * progress * progress / 2.0;
        low.push_back({x, low_m});
        raised.push_back(
            {x, low_m + kWidthM * std::tan(radians(kBankDeg * progress * progress))});
    }
    // Centred on z = 0, as a lane is, with the raised edge on the right.
    return twisted("piece_corkscrew",
                   twisted_prisms(low, -0.5 * kWidthM, raised, 0.5 * kWidthM));
}

// Five of the tallest bumps (0.4 m, 10 m long, 1 m apart), one hull each.
Obstacle bumps() {
    constexpr double kHeightM = 0.4;
    constexpr double kLengthM = 10.0;
    constexpr double kSpacingM = 11.0;
    std::vector<Solid> humps;
    for (int i = 0; i < 5; ++i) {
        const double x = i * kSpacingM;
        Hull hull;
        for (const double z : {-4.0, 4.0}) {
            hull.points_m.push_back({x, -kBaseDepthM, z});
            hull.points_m.push_back({x, 0.0, z});
            hull.points_m.push_back({x + 0.5 * kLengthM, kHeightM, z});
            hull.points_m.push_back({x + kLengthM, 0.0, z});
            hull.points_m.push_back({x + kLengthM, -kBaseDepthM, z});
        }
        humps.emplace_back(std::move(hull));
    }
    // The up face only: the down face leans forward, so forward travel would read as rebound.
    const Profile up_face = {{0.0, 0.0}, {0.5 * kLengthM, kHeightM}};
    return {"piece_bumps", humps, humps, profile_normals(up_face), {}};
}

// The right-hand wall of the tightest halfpipe (radius 5 m), its foot along z = 0. The car
// comes along the wall, so each hit meets its end: fully_on the flat end face, the
// straddling attitudes the foot of the curve.
Obstacle halfpipe() {
    constexpr double kRadiusM = 5.0;
    constexpr double kThicknessM = 0.3;
    constexpr double kLengthM = 25.0;
    constexpr int kSegments = 16;
    const auto at = [](double x, int segment, double arc_radius_m) -> Vec3 {
        const double angle = radians(90.0) * segment / kSegments;
        return {x, kRadiusM - arc_radius_m * std::cos(angle), arc_radius_m * std::sin(angle)};
    };
    std::vector<Solid> facets;
    std::vector<Vec3> normals;
    for (int i = 0; i < kSegments; ++i) {
        Hull hull;
        for (const double x : {0.0, kLengthM}) {
            for (const double radius_m : {kRadiusM, kRadiusM + kThicknessM}) {
                hull.points_m.push_back(at(x, i, radius_m));
                hull.points_m.push_back(at(x, i + 1, radius_m));
            }
        }
        facets.emplace_back(std::move(hull));
        normals.push_back(up_normal(at(0.0, i, kRadiusM), at(0.0, i + 1, kRadiusM),
                                    at(kLengthM, i, kRadiusM)));
    }
    return {"piece_halfpipe", facets, facets, normals, {}};
}

// The exit slope of the steepest catch pit, met from the pit floor: the pit is raised by
// its depth, so its bottom is the ground, and the floor after it is a box. The pit is
// steepest with the shortest gap (3 m) behind the highest lip (radius 140 m, 8 deg).
Obstacle pit_exit() {
    constexpr double kDepthM = 0.5;
    constexpr double kGapM = 3.0;
    constexpr double kHalfWidthM = 4.0;
    const double lip_m = curved_profile(140.0 * radians(kLipDeg), kLipDeg).back()[1];
    const double run_in_m = (lip_m + kDepthM) / std::tan(radians(30.0));
    const double run_out_m = kDepthM / std::tan(radians(8.0));
    const double squeeze = std::min(1.0, kGapM / (run_in_m + run_out_m));
    const Profile exit = {{0.0, 0.0}, {run_out_m * squeeze, kDepthM}};
    std::vector<Solid> solids = slope_pieces(exit, -kHalfWidthM, kHalfWidthM);
    solids.emplace_back(box_between({exit.back()[0], -kBaseDepthM, -kHalfWidthM},
                                    {40.0, kDepthM, kHalfWidthM}));
    return {"piece_ramp_gap", solids, solids, profile_normals(exit), {}};
}

}  // namespace

double energy_allowance_j(double mass_kg, double start_kinetic_j) {
    const double free_fall_step_j = 0.5 * mass_kg * 9.81 * 9.81 / (120.0 * 120.0);
    return free_fall_step_j + kEnergyShare * start_kinetic_j;
}

std::vector<Attitude> slope_attitudes() {
    return {{.name = "level"},
            {.name = "nose_down_10", .pitch_deg = -10.0},
            {.name = "roll_10", .roll_deg = 10.0}};
}

std::vector<Attitude> kicker_attitudes() {
    return {{.name = "straddling"},
            {.name = "fully_on", .lateral_m = 1.5},
            {.name = "straddling_roll_10", .roll_deg = 10.0}};
}

std::vector<Hit> at_every_speed(const Obstacle& obstacle,
                                const std::vector<Attitude>& attitudes,
                                std::span<const double> speeds_m_s) {
    std::vector<Hit> list;
    for (const Attitude& attitude : attitudes) {
        for (const double speed : speeds_m_s) {
            list.push_back({obstacle, attitude, speed});
        }
    }
    return list;
}

Profile curved_profile(double length_m, double lip_angle_deg) {
    const int segments =
        std::max(static_cast<int>(std::ceil(lip_angle_deg / kMaxKinkDeg)), kFewestSegments);
    const double segment_m = length_m / segments;
    Profile profile = {{0.0, 0.0}};
    double height_m = 0.0;
    for (int i = 1; i <= segments; ++i) {
        height_m += segment_m * std::tan(radians(lip_angle_deg * i / segments));
        profile.push_back({i * segment_m, height_m});
    }
    return profile;
}

std::vector<Solid> slope_pieces(const Profile& profile, double z_min_m, double z_max_m) {
    std::vector<Solid> pieces;
    for (std::size_t i = 1; i < profile.size(); ++i) {
        Hull hull;
        for (const auto& [x, height_m] : {profile[i - 1], profile[i]}) {
            for (const double z : {z_min_m, z_max_m}) {
                hull.points_m.push_back({x, height_m, z});
                hull.points_m.push_back({x, -kBaseDepthM, z});
            }
        }
        pieces.emplace_back(std::move(hull));
    }
    return pieces;
}

std::vector<Solid> slope_boxes(const Profile& profile, double z_min_m, double z_max_m) {
    std::vector<Solid> boxes;
    for (std::size_t i = 1; i < profile.size(); ++i) {
        const auto [x0, h0] = profile[i - 1];
        const auto [x1, h1] = profile[i];
        const double angle = std::atan2(h1 - h0, x1 - x0);
        const double half_depth = 0.5 * kSlopeBoxDepthM;
        Box box;
        // The middle of the top face, moved half the depth into the slope.
        box.centre_m = {0.5 * (x0 + x1) + half_depth * std::sin(angle),
                        0.5 * (h0 + h1) - half_depth * std::cos(angle),
                        0.5 * (z_min_m + z_max_m)};
        box.half_size_m = {0.5 * std::hypot(x1 - x0, h1 - h0), half_depth,
                           0.5 * (z_max_m - z_min_m)};
        box.rotation_xyzw = {0.0, 0.0, std::sin(0.5 * angle), std::cos(0.5 * angle)};
        boxes.emplace_back(box);
    }
    return boxes;
}

std::vector<Solid> twisted_prisms(const Profile& low, double z_low_m, const Profile& high,
                                  double z_high_m) {
    std::vector<Solid> prisms;
    for (std::size_t i = 1; i < low.size(); ++i) {
        const Vec3 low0 = {low[i - 1][0], low[i - 1][1], z_low_m};
        const Vec3 low1 = {low[i][0], low[i][1], z_low_m};
        const Vec3 high0 = {high[i - 1][0], high[i - 1][1], z_high_m};
        const Vec3 high1 = {high[i][0], high[i][1], z_high_m};
        // Split as the game's mesh is (course_mesh.rs `loft`), on the lower diagonal. One
        // convex hull over the quad would stand on the higher one.
        prisms.emplace_back(prism({low0, low1, high0}));
        prisms.emplace_back(prism({low1, high1, high0}));
    }
    return prisms;
}

std::vector<Obstacle> obstacles() {
    return {
        slope("face_15", {{0.0, 0.0}, {8.0, 8.0 * std::tan(radians(15.0))}}),
        slope("face_30", {{0.0, 0.0}, {6.0, 6.0 * std::tan(radians(30.0))}}),
        slope("ramp_18", curved_profile(12.0, 18.0)),
        kicker("kicker", curved_profile(10.0, 20.0), 3.0),
        block("wall_0.3", {0.0, 0.0, -6.0}, {0.3, 6.0, 6.0}, 0.3),
        block("wall_1.0", {0.0, 0.0, -6.0}, {1.0, 6.0, 6.0}, 1.0),
        // The car's right side overlaps the wall's end by 0.4 m.
        block("edge", {0.0, 0.0, 0.6}, {1.0, 6.0, 6.6}, {}),
        // A table top whose edge is under the car's nose.
        block("lip", {0.0, 0.0, -6.0}, {3.0, 2.0, 6.0}, {}),
    };
}

std::vector<Hit> piece_hits() {
    const std::vector<std::pair<Obstacle, std::vector<Attitude>>> pieces = {
        {slope("piece_ramp", curved_profile(kRampLengthM, kLipDeg)), slope_attitudes()},
        {kicker("piece_kicker", curved_profile(kRampLengthM, kLipDeg), 3.5),
         kicker_attitudes()},
        {corkscrew(), kicker_attitudes()},
        {bumps(), slope_attitudes()},
        {halfpipe(), kicker_attitudes()},
        {pit_exit(), slope_attitudes()},
    };
    std::vector<Hit> list;
    for (const auto& [obstacle, attitudes] : pieces) {
        const std::vector<Hit> added = at_every_speed(obstacle, attitudes, kPieceSpeedsMS);
        list.insert(list.end(), added.begin(), added.end());
    }
    return list;
}

std::vector<Hit> hits(std::span<const double> speeds_m_s) {
    const std::vector<Attitude> on_slope = slope_attitudes();
    const std::vector<Attitude> on_kicker = kicker_attitudes();
    const std::vector<Attitude> into_wall = {{.name = "square"},
                                             {.name = "yaw_30", .yaw_deg = 30.0},
                                             {.name = "nose_down_20", .pitch_deg = -20.0},
                                             {.name = "roll_20", .roll_deg = 20.0}};
    const std::vector<Attitude> past_edge = {{.name = "level"},
                                             {.name = "yaw_15", .yaw_deg = 15.0},
                                             {.name = "yaw_-15", .yaw_deg = -15.0},
                                             {.name = "roll_20", .roll_deg = 20.0}};
    // 2.25 m puts the lower body box 0.2 m below the 2 m table top.
    const std::vector<Attitude> onto_lip = {
        {.name = "level", .height_m = 2.25},
        {.name = "nose_up_15", .pitch_deg = 15.0, .height_m = 2.25},
        {.name = "nose_down_15", .pitch_deg = -15.0, .height_m = 2.25}};

    std::vector<Hit> list;
    for (const Obstacle& obstacle : obstacles()) {
        const std::vector<Attitude>& attitudes =
            obstacle.name == "kicker"             ? on_kicker
            : obstacle.name.starts_with("wall_")  ? into_wall
            : obstacle.name == "edge"             ? past_edge
            : obstacle.name == "lip"              ? onto_lip
                                                  : on_slope;
        const std::vector<Hit> added = at_every_speed(obstacle, attitudes, speeds_m_s);
        list.insert(list.end(), added.begin(), added.end());
    }
    return list;
}

}  // namespace hard_hits

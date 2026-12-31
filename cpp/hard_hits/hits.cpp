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

Obstacle kicker() {
    constexpr double kWidthM = 3.0;
    const Profile profile = curved_profile(10.0, 20.0);
    const std::vector<Solid> pieces = kicker_prisms(profile, kWidthM);
    std::vector<Vec3> normals;
    for (const Solid& solid : pieces) {
        const std::vector<Vec3>& p = std::get<Hull>(solid).points_m;
        normals.push_back(up_normal(p[0], p[2], p[4]));
    }
    return {"kicker", pieces, pieces, normals, {}};
}

// An upright block; a wall if it has a far face to stay in front of.
Obstacle block(std::string name, const Vec3& low, const Vec3& high,
               std::optional<double> far_face_x_m) {
    return {std::move(name), {box_between(low, high)}, {hull_between(low, high)}, {},
            far_face_x_m};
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

}  // namespace

double energy_allowance_j(double start_kinetic_j) {
    return kFreeFallStepJ + kEnergyShare * start_kinetic_j;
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

std::vector<Solid> kicker_prisms(const Profile& profile, double width_m) {
    std::vector<Solid> prisms;
    for (std::size_t i = 1; i < profile.size(); ++i) {
        const auto [x0, h0] = profile[i - 1];
        const auto [x1, h1] = profile[i];
        const Vec3 flat0 = {x0, 0.0, 0.0};
        const Vec3 flat1 = {x1, 0.0, 0.0};
        const Vec3 high0 = {x0, h0, width_m};
        const Vec3 high1 = {x1, h1, width_m};
        // Split as the game's mesh is (course_mesh.rs `loft`), on the lower diagonal. One
        // convex hull over the quad would stand on the higher one.
        prisms.emplace_back(prism({flat0, flat1, high0}));
        prisms.emplace_back(prism({flat1, high1, high0}));
    }
    return prisms;
}

std::vector<Obstacle> obstacles() {
    return {
        slope("face_15", {{0.0, 0.0}, {8.0, 8.0 * std::tan(radians(15.0))}}),
        slope("face_30", {{0.0, 0.0}, {6.0, 6.0 * std::tan(radians(30.0))}}),
        slope("ramp_18", curved_profile(12.0, 18.0)),
        kicker(),
        block("wall_0.3", {0.0, 0.0, -6.0}, {0.3, 6.0, 6.0}, 0.3),
        block("wall_1.0", {0.0, 0.0, -6.0}, {1.0, 6.0, 6.0}, 1.0),
        // The car's right side overlaps the wall's end by 0.4 m.
        block("edge", {0.0, 0.0, 0.6}, {1.0, 6.0, 6.6}, {}),
        // A table top whose edge is under the car's nose.
        block("lip", {0.0, 0.0, -6.0}, {3.0, 2.0, 6.0}, {}),
    };
}

std::vector<Hit> hits(std::span<const double> speeds_m_s) {
    const std::vector<Attitude> on_slope = {{.name = "level"},
                                            {.name = "nose_down_10", .pitch_deg = -10.0},
                                            {.name = "roll_10", .roll_deg = 10.0}};
    const std::vector<Attitude> on_kicker = {
        {.name = "straddling"},
        {.name = "fully_on", .lateral_m = 1.5},
        {.name = "straddling_roll_10", .roll_deg = 10.0}};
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

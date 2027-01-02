// The obstacle generator's own shapes, as `cargo run -p nl-rules --example obstacle_throws`
// writes them (crates/nl-rules/src/obstacle_throws.rs), and the hits on them.
#pragma once

#include <string>
#include <string_view>
#include <vector>

#include "hits.hpp"

namespace hard_hits {

enum class AttitudeSet { slope, kicker };

// One piece, or pieces side by side, as the car meets it.
struct Shape {
    Obstacle obstacle;
    AttitudeSet attitudes = AttitudeSet::slope;
    // 1, or -1 for a shape on the car's left, whose attitudes are mirrored.
    double side = 1.0;
    // Faces leaning along +X, left out of the obstacle's slope normals.
    int dropped_normals = 0;
};

struct Variation {
    std::string obstacle;
    std::string name;
    // Empty for a variation with no solids (plates), which has no hit.
    std::vector<Shape> shapes;
};

struct Shapes {
    // The exporter's fingerprint of the shapes, carried into the results.
    std::string hash;
    std::vector<Variation> variations;
};

// `file_name` only labels errors. Throws ninelives::Error on anything it does not expect.
Shapes parse_shapes(std::string_view text, std::string_view file_name);

// Every shape of a variation at each of its attitudes and each of kPieceSpeedsMS.
std::vector<Hit> variation_hits(const Variation& variation);

}  // namespace hard_hits

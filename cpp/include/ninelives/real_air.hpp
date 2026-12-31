// EXPERIMENT: real tank behaviour, off unless NL_AIR_TABLE / NL_AIR_WEIGHT / NL_SHELL_KG are set.
#pragma once
#include <vector>
namespace ninelives {
struct RealAir {
    std::vector<float> gate, exhaust;  // on an even grid of tank fill 0..1
    bool weighs = false;
    double shell_kg = 0.0;
    bool has_table() const { return !gate.empty(); }
    bool adds_mass() const { return weighs || shell_kg > 0.0; }
    static float at(const std::vector<float>& t, float fill);
};
const RealAir& real_air();
}  // namespace ninelives

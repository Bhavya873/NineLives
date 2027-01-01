// The second air model (configs/pressure_air.toml, docs/reported-car.md): the gas left in the
// tank cools and loses pressure, a regulator feeds choked nozzles, and the outside air thins
// with height. The same rules and f32 arithmetic as crates/nl-rules/src/pressure_air.rs. No
// physics engine here.
//
// Every nozzle has the same shape, so its thrust and exhaust speed are the same multiple of
// its own full push: one gate and one exhaust speed serve them all.
#pragma once

#include <optional>

#include "ninelives/config.hpp"
#include "ninelives/frames.hpp"

namespace ninelives {

// What the nozzles do at one fill and height.
struct NozzleFlow {
    // Thrust as a multiple of a full tank's at sea level.
    float gate;
    // Thrust over mass flow, in m/s; infinite when nothing flows.
    float exhaust_speed_m_s;
};

class PressureAir {
public:
    // Throws on values that cannot work together: a curve that does not reach from a full
    // tank down to an empty one, or a regulator that cannot push at sea level.
    explicit PressureAir(PressureAirConfig config);

    // `fill_share` of a full tank's gas left, `height_m` above sea level.
    NozzleFlow nozzle_flow(float fill_share, float height_m) const;
    // The outside air's, by the standard atmosphere's first layer.
    float outside_pressure_pa(float height_m) const;
    float air_density_kg_m3(float height_m) const;
    // Where the gas' weight acts, from the body frame's origin (repo axes).
    Vec3 tank_centre_m() const;

private:
    // The gas left at `density_kg_m3`, read between the curve's rows; none below its first.
    std::optional<CurvePoint> tank_at(float density_kg_m3) const;
    float outside_temperature_k(float height_m) const;

    PressureAirConfig config_;
    float full_density_kg_m3_;
    float exit_area_ratio_;
    float vacuum_thrust_coefficient_;
    // Choked mass flow = this x pressure x throat area / sqrt(R x temperature).
    float flow_coefficient_;
    // The nozzles push only while their pressure is above this many outside pressures.
    float lowest_pressure_ratio_;
    // A nozzle's thrust over its throat area at the regulator's pressure at sea level, Pa.
    float full_thrust_per_throat_pa_;
    // The power that turns a temperature ratio into a pressure ratio.
    float pressure_exponent_;
};

}  // namespace ninelives

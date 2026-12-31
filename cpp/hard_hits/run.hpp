// Throws the car at an obstacle and measures what happens.
#pragma once

#include "hits.hpp"
#include "ninelives/simulator.hpp"

namespace hard_hits {

struct HitResult {
    // The worst of the start offsets in every number.
    Outcome worst;
    int failed_offsets = 0;
};

// `setup` gives the car, the contact settings and the steps per tick; it must have no air.
// Its solids are replaced by the hit's obstacle.
HitResult run_hit(const ninelives::SimulatorSetup& setup, const Hit& hit, Form form);

// Whether the straight path from `from` to `to` (MuJoCo axes) enters a fixed box or mesh.
bool enters(const mjModel& model, const mjData& data, int geom, const mjtNum* from,
            const mjtNum* to);

}  // namespace hard_hits

// What the simulator throws: `Error` for bad input and its limits, `SimulationFault` for a
// car MuJoCo broke.
#pragma once

#include <stdexcept>
#include <string>

namespace ninelives {

class Error : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

// MuJoCo warned that a car's state is no longer to be trusted. A reset of that car clears it.
class SimulationFault : public Error {
public:
    SimulationFault(int warning, double time_s)
        : Error("the simulation broke at " + std::to_string(time_s) + " s (MuJoCo warning " +
                std::to_string(warning) + "); reset it"),
          warning_(warning),
          time_s_(time_s) {}

    // The `mjtWarning` number.
    int warning() const { return warning_; }
    double time_s() const { return time_s_; }

private:
    int warning_;
    double time_s_;
};

}  // namespace ninelives

// Valve lag and air use match nl-sim for the same commands. The trace is written by
// crates/nl-sim/tests/actuator_trace.rs from the Rapier sim.
#include <sstream>
#include <string>
#include <vector>

#include "check.hpp"

namespace {

using ninelives::kNozzleCount;

std::vector<std::string> fields(const std::string& line) {
    std::istringstream stream(line);
    std::vector<std::string> result;
    for (std::string field; std::getline(stream, field, ',');) {
        result.push_back(field);
    }
    return result;
}

// Both sims work in f32; their exp() may differ in the last bit.
constexpr double kOpeningTolerance = 1e-6;
// A few last-bit steps of an f32 near 1000 kg, summed over the run.
constexpr double kAirToleranceKg = 1e-3;

void matches_the_conventions(const std::string& repo) {
    std::istringstream trace(check::read(repo + "/cpp/tests/data/nlsim_actuators.csv"));
    std::string line;
    std::getline(trace, line);
    const std::vector<std::string> header = fields(line);
    check::that(header.size() == 3 + kNozzleCount, "header length");
    check::that(std::stof(header[0]) == ninelives::kPhysicsDtS, "physics step");
    check::that(std::stof(header[1]) == ninelives::kGravityMS2, "gravity");
    check::near(std::stod(header[2]), ninelives::kTyreRollInfluence, 1e-6, "tyre roll influence");
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        check::that(header[3 + i] == ninelives::kNozzleNames[i], "nozzle order");
    }
}

// Replays one mode's rows; returns how many there were.
int replay(const std::string& repo, const std::string& mode) {
    auto setup = check::repo_setup(repo);
    setup.mode = mode;
    ninelives::Simulator sim(setup);
    sim.reset({.position_m = {0.0, 1000.0, 0.0}});

    std::istringstream trace(check::read(repo + "/cpp/tests/data/nlsim_actuators.csv"));
    std::string line;
    std::getline(trace, line);
    int rows = 0;
    while (std::getline(trace, line)) {
        const std::vector<std::string> row = fields(line);
        if (row.at(0) != mode) {
            continue;
        }
        check::that(row.size() == 3 + 2 * kNozzleCount, "row length");
        ninelives::Controls controls;
        for (std::size_t i = 0; i < kNozzleCount; ++i) {
            controls.throttles[i] = std::stof(row[1 + i]);
        }
        sim.step(controls);
        const std::string at = mode + " step " + std::to_string(rows) + " ";
        for (std::size_t i = 0; i < kNozzleCount; ++i) {
            check::near(sim.valves().effective()[i], std::stod(row[1 + kNozzleCount + i]),
                        kOpeningTolerance, at + "valve " + std::to_string(i));
        }
        check::near(sim.tank().air_kg(), std::stod(row[1 + 2 * kNozzleCount]), kAirToleranceKg,
                    at + "air left");
        check::near(sim.tank().air_used_kg(), std::stod(row[2 + 2 * kNozzleCount]),
                    kAirToleranceKg, at + "air used");
        ++rows;
    }
    return rows;
}

void matches_nl_sim_until_the_realistic_tank_is_dry(const std::string& repo) {
    check::that(replay(repo, "realistic") == 720, "720 realistic rows");
}

void matches_nl_sim_with_unlimited_air(const std::string& repo) {
    check::that(replay(repo, "arcade") == 720, "720 arcade rows");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"matches the conventions", matches_the_conventions},
         {"matches nl-sim until the tank is dry", matches_nl_sim_until_the_realistic_tank_is_dry},
         {"matches nl-sim with unlimited air", matches_nl_sim_with_unlimited_air}});
}

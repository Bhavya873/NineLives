// The whole test framework: named cases, checks that say what went wrong, and the repo's
// config files. Every test program takes the repo root as its argument.
#pragma once

#include <array>
#include <cmath>
#include <cstdio>
#include <exception>
#include <fstream>
#include <initializer_list>
#include <source_location>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

#include "ninelives/simulator.hpp"

namespace check {

inline std::string where(const std::source_location& at) {
    return std::string(at.file_name()) + ":" + std::to_string(at.line()) + ": ";
}

inline void that(bool passed, const std::string& claim,
                 const std::source_location at = std::source_location::current()) {
    if (!passed) {
        throw std::runtime_error(where(at) + claim);
    }
}

inline void near(double actual, double expected, double tolerance, const std::string& name,
                 const std::source_location at = std::source_location::current()) {
    if (!(std::abs(actual - expected) <= tolerance)) {
        std::ostringstream message;
        message.precision(9);
        message << where(at) << name << " is " << actual << ", expected " << expected << " +- "
                << tolerance;
        throw std::runtime_error(message.str());
    }
}

// Passes when `action` throws an exception whose message holds `words`.
template <typename Action>
void throws(Action action, const std::string& words,
            const std::source_location at = std::source_location::current()) {
    try {
        action();
    } catch (const std::exception& error) {
        that(std::string(error.what()).find(words) != std::string::npos,
             "the error \"" + std::string(error.what()) + "\" does not mention " + words, at);
        return;
    }
    that(false, "expected an error mentioning " + words, at);
}

struct Case {
    const char* name;
    void (*run)(const std::string& repo);
};

inline int run(int argc, char** argv, std::initializer_list<Case> cases) {
    if (argc != 2) {
        std::fprintf(stderr, "usage: %s <repo root>\n", argv[0]);
        return 2;
    }
    int failed = 0;
    for (const Case& test : cases) {
        try {
            test.run(argv[1]);
            std::printf("ok    %s\n", test.name);
        } catch (const std::exception& error) {
            std::printf("FAIL  %s\n      %s\n", test.name, error.what());
            ++failed;
        }
    }
    return failed == 0 ? 0 : 1;
}

inline std::string read(const std::string& path) {
    std::ifstream file(path, std::ios::binary);
    if (!file) {
        throw std::runtime_error("cannot read " + path);
    }
    std::ostringstream text;
    text << file.rdbuf();
    return text.str();
}

inline ninelives::SimulatorSetup repo_setup(const std::string& repo) {
    return {.urdf = read(repo + "/assets/car/car.urdf"),
            .vehicle_toml = read(repo + "/configs/vehicle.toml"),
            .modes_toml = read(repo + "/configs/modes.toml"),
            .scenarios_toml = read(repo + "/configs/scenarios.toml")};
}

inline void step_for(ninelives::Simulator& sim, int steps,
                     const ninelives::Controls& controls = {}) {
    for (int i = 0; i < steps; ++i) {
        sim.step(controls);
    }
}

// One line of a CSV file with no quoted fields.
inline std::vector<std::string> fields(const std::string& line) {
    std::istringstream stream(line);
    std::vector<std::string> result;
    for (std::string field; std::getline(stream, field, ',');) {
        result.push_back(field);
    }
    return result;
}

// `text` with the first `from` replaced; fails if it is not there.
inline std::string replaced(std::string text, const std::string& from, const std::string& to) {
    const std::size_t at = text.find(from);
    that(at != std::string::npos, "config no longer holds: " + from);
    text.replace(at, from.size(), to);
    return text;
}

// The repo's car with no air, so nothing outside it pushes but gravity.
inline ninelives::SimulatorSetup no_air(const std::string& repo) {
    auto setup = repo_setup(repo);
    setup.vehicle_toml =
        replaced(setup.vehicle_toml, "air_density_kg_m3 = 1.2", "air_density_kg_m3 = 0.0");
    return setup;
}

// The four lift nozzles at one throttle.
inline ninelives::Controls lift(float throttle) {
    ninelives::Controls controls;
    for (std::size_t i = 0; i < 4; ++i) {
        controls.throttles[i] = throttle;
    }
    return controls;
}

// `--car reported` with the pressure air model.
inline ninelives::SimulatorSetup reported_pressure_setup(const std::string& repo) {
    return {.urdf = read(repo + "/assets/car/car_reported.urdf"),
            .vehicle_toml = read(repo + "/configs/vehicle_reported.toml"),
            .modes_toml = read(repo + "/configs/modes_reported.toml") + "\n" +
                          read(repo + "/configs/pressure_air.toml"),
            .scenarios_toml = read(repo + "/configs/scenarios.toml")};
}

struct Weighed {
    double mass_kg = 0.0;
    // Repo axes, from the chassis origin.
    ninelives::Vec3 centre_m{};
    // MuJoCo chassis axes, about the centre of mass, row major.
    std::array<double, 9> inertia{};
};

// Sums every body of the model with its joints at zero, without the simulator's own sum.
inline Weighed weigh(const ninelives::Simulator& sim) {
    const mjModel& model = sim.model().mujoco();
    const int chassis = sim.model().ids().chassis_body;
    const ninelives::DataPtr data(mj_makeData(&model));
    mj_kinematics(&model, data.get());
    std::vector<ninelives::Vec3> at(static_cast<std::size_t>(model.nbody));
    Weighed total;
    ninelives::Vec3 moment{};
    for (int body = 1; body < model.nbody; ++body) {
        for (int k = 0; k < 3; ++k) {
            at[static_cast<std::size_t>(body)][static_cast<std::size_t>(k)] =
                data->xipos[3 * body + k] - data->xpos[3 * chassis + k];
        }
        total.mass_kg += model.body_mass[body];
        for (std::size_t k = 0; k < 3; ++k) {
            moment[k] += model.body_mass[body] * at[static_cast<std::size_t>(body)][k];
        }
    }
    const ninelives::Vec3 centre = {moment[0] / total.mass_kg, moment[1] / total.mass_kg,
                         moment[2] / total.mass_kg};
    for (int body = 1; body < model.nbody; ++body) {
        ninelives::Vec3 r{};
        for (std::size_t k = 0; k < 3; ++k) {
            r[k] = at[static_cast<std::size_t>(body)][k] - centre[k];
        }
        const double square = r[0] * r[0] + r[1] * r[1] + r[2] * r[2];
        const mjtNum* axes = data->ximat + 9 * body;
        for (std::size_t row = 0; row < 3; ++row) {
            for (std::size_t column = 0; column < 3; ++column) {
                double value = model.body_mass[body] *
                               ((row == column ? square : 0.0) - r[row] * r[column]);
                for (std::size_t k = 0; k < 3; ++k) {
                    value += axes[3 * row + k] * model.body_inertia[3 * body + static_cast<int>(k)] *
                             axes[3 * column + k];
                }
                total.inertia[3 * row + column] += value;
            }
        }
    }
    total.centre_m = ninelives::to_repo(centre);
    return total;
}

}  // namespace check

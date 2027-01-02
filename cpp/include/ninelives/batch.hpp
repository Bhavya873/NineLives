// Many cars stepped together on a fixed pool of threads, one mjModel and mjData each, so
// the threads share nothing and the results do not depend on how many there are. Each
// step writes every car's state into one row of floats, which the Rust rules read
// (crates/nl-sim/src/world/external.rs).
#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <exception>
#include <memory>
#include <mutex>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "ninelives/simulator.hpp"
#include "ninelives/thread_pool.hpp"

namespace ninelives {

// Each field of a car's row and its width, in order. Python checks it against Rust's
// `ROW_FIELDS`.
inline constexpr std::array<std::pair<std::string_view, std::size_t>, 14> kRowFields{{
    {"position_m", 3},
    {"rotation_xyzw", 4},
    {"linear_velocity_m_s", 3},
    {"angular_velocity_rad_s", 3},
    {"linear_velocity_before_step_m_s", 3},
    {"angular_velocity_before_step_rad_s", 3},
    {"wheel_contact", kWheelCount},
    {"suspension_m", kWheelCount},
    {"valve_openings", kNozzleCount},
    {"air_kg", 1},
    {"air_used_kg", 1},
    {"tank_idle_s", 1},
    {"contact_count", 1},
    // position, distance, on the roof, normal, on a solid
    {"contacts", kMaxBodyContacts * 9},
}};

inline constexpr std::size_t kRowLength = [] {
    std::size_t total = 0;
    for (const auto& field : kRowFields) {
        total += field.second;
    }
    return total;
}();

// Each field of a car's command and its width, in order. Python checks it against Rust's
// `COMMAND_FIELDS`.
inline constexpr std::array<std::pair<std::string_view, std::size_t>, 5> kCommandFields{{
    {"throttles", kNozzleCount},
    {"pedal", 1},
    {"steer", 1},
    {"push_n_s", 3},
    {"angular_push_n_m_s", 3},
}};

inline constexpr std::size_t kCommandLength = [] {
    std::size_t total = 0;
    for (const auto& field : kCommandFields) {
        total += field.second;
    }
    return total;
}();

// Each field of a drawn car's row and its width, in order, as `DrawnCar`. Python checks
// it against Rust's `CAR_FIELDS`.
inline constexpr std::array<std::pair<std::string_view, std::size_t>, 10> kCarFields{{
    {"mass_kg", 1},
    {"center_of_mass_m", 3},
    {"inertia_kg_m2", 3},
    {"max_force_n", kNozzleCount},
    {"valve_time_constant_s", 1},
    {"friction_slip", 1},
    {"ground_friction", 1},
    {"thrust_scale", 1},
    {"unlimited_air", 1},
    {"tank_capacity_kg", 1},
}};

inline constexpr std::size_t kCarLength = [] {
    std::size_t total = 0;
    for (const auto& field : kCarFields) {
        total += field.second;
    }
    return total;
}();

// A car MuJoCo broke on a step (`SimulationFault`).
struct CarFault {
    std::size_t car = 0;
    int warning = 0;
    double time_s = 0.0;
    std::string message;
};

class Batch {
public:
    // `cars` cars at the start of `Simulator`, stepped on `threads` threads (never more
    // than there are cars).
    Batch(const SimulatorSetup& setup, std::size_t cars, std::size_t threads);

    std::size_t cars() const { return cars_.size(); }
    std::size_t threads() const { return pool_.blocks(); }
    // Resets one car at `pose` with `air_kg` in its tank, as `drawn` or, without one, as
    // the configs' car, on flat ground with the solids of `course` and the slippery
    // `patches` if it has any, in `wind` (calm without one). A fault in the placed car is
    // reported by the next step.
    void place(std::size_t car, const Pose& pose, float air_kg,
               const std::optional<DrawnCar>& drawn = std::nullopt,
               std::span<const Solid> course = {}, const WindSetting& wind = {},
               std::span<const GripPatch> patches = {});
    // One physics step of the cars marked in `active`, with `commands` (cars x
    // kCommandLength).
    // Writes `rows` (cars x kRowLength); the others' rows are zero. If a car fails, the
    // rest still step and the first failure by car number is thrown. `samples` is empty,
    // or one per car to fill with what a recording keeps of the active ones.
    void step(std::span<const float> commands, std::span<const bool> active,
              std::span<float> rows, std::span<RunSample> samples = {});
    // `step`, except that a car MuJoCo broke is no failure: its row is zero and it is
    // listed, in car order. It stays broken until it is placed again.
    std::vector<CarFault> step_isolating_faults(std::span<const float> commands,
                                                std::span<const bool> active,
                                                std::span<float> rows,
                                                std::span<RunSample> samples = {});
    const Simulator& car(std::size_t index) const { return *cars_.at(index); }

private:
    struct Job {
        std::span<const float> commands;
        std::span<const bool> active;
        std::span<float> rows;
        std::span<RunSample> samples;
    };

    struct Failure {
        std::size_t car = 0;
        std::exception_ptr error;
    };

    // What one thread's cars did on a step.
    struct ThreadReport {
        Failure failure;
        std::vector<CarFault> faults;
    };

    static void step_block(void* batch, std::size_t block) noexcept;
    void step_car(std::size_t car);

    std::vector<std::unique_ptr<Simulator>> cars_;
    ThreadPool pool_;
    // The first car of the next chunk a thread takes.
    std::atomic<std::size_t> next_car_{0};
    std::size_t chunk_ = 1;
    // One slot per thread, so threads never share one: its faulted cars, and its lowest
    // car that failed otherwise and why.
    std::vector<ThreadReport> reports_;
    Job job_{};
    std::mutex mutex_;
};

}  // namespace ninelives

// Writes each recorded run to its own MCAP file (docs/recording.md). The simulator thread
// copies fixed-size records into a bounded queue; a writer thread turns them into protobuf
// messages in zstd chunks. A run's file is `seed_<n>.mcap.partial` until `finish` has
// written every kept file, so a stopped or failed recording never looks complete.
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <map>
#include <memory>
#include <span>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "ninelives/sample.hpp"

namespace ninelives {

// The controller's state after a step, as a row of floats: each field's name and width.
// Python checks it against Rust's (crates/nl-py/src/mujoco_episodes.rs).
inline constexpr std::array<std::pair<std::string_view, std::size_t>, 9> kControlFields{{
    {"commanded_throttles", kNozzleCount},
    {"ai_in_control", 1},
    {"policy_out_of_envelope", 1},
    {"has_allocation", 1},
    {"requested_wrench", 6},
    {"predicted_wrench", 6},
    {"saturated", kNozzleCount},
    {"iterations", 1},
    {"thrusters_locked", 1},
}};

inline constexpr std::size_t kControlLength = [] {
    std::size_t total = 0;
    for (const auto& field : kControlFields) {
        total += field.second;
    }
    return total;
}();

inline constexpr std::size_t kMaxStepEvents = 4;
inline constexpr std::size_t kMaxEventBytes = 384;

// One event of one car's latest step.
struct StepEvent {
    std::size_t car = 0;
    std::string json;
};

// One run to record: which car of the batch flies it, and the world that car flies in.
struct RecordedRun {
    std::size_t car = 0;
    std::uint64_t seed = 0;
    std::vector<Obstacle> obstacles;
    // The car's course as course-file JSON; empty without one.
    std::string course_json;
};

class Recorder {
public:
    using Metadata = std::map<std::string, std::string>;

    struct Options {
        std::filesystem::path directory;
        // Cars in the batch being recorded.
        std::size_t cars = 0;
        std::vector<RecordedRun> runs;
        std::size_t queue_records = 4096;
    };

    // Creates the directory. Throws if it already holds recordings.
    explicit Recorder(Options options);
    // Deletes the files of a recording that was not finished.
    ~Recorder();
    Recorder(const Recorder&) = delete;
    Recorder& operator=(const Recorder&) = delete;

    // Where `Batch::step` puts each car's sample.
    std::span<RunSample> samples() { return samples_; }
    // Queues the latest step of the active recorded cars: their samples, `control` (cars x
    // kControlLength) and `events` (ordered by car). Waits while the queue is full. Throws
    // if writing failed.
    void push(std::span<const bool> active, std::span<const float> control,
              std::span<const StepEvent> events);
    // Completes the files of the seeds in `keep`, with that metadata, and deletes the
    // rest. Nothing can be pushed afterwards.
    void finish(const std::map<std::uint64_t, Metadata>& keep);
    // How often `push` found the queue full.
    std::uint64_t waits() const;

private:
    struct Record;
    class Run;
    class Writer;

    std::vector<RunSample> samples_;
    // By car; null for a car that is not recorded.
    std::vector<std::unique_ptr<Run>> runs_;
    std::unique_ptr<Writer> writer_;
    bool finished_ = false;
};

}  // namespace ninelives

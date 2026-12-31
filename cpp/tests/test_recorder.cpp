// The recorder and what it samples: forces that point the right way, files that get their
// final name only when complete, a queue that waits when full, and writes that fail loudly.
// What the files hold is checked from Python, with the official MCAP reader
// (python/tests/test_recording.py).
#include <sys/resource.h>

#include <chrono>
#include <csignal>
#include <filesystem>
#include <string>
#include <vector>

#include "check.hpp"
#include "ninelives/batch.hpp"
#include "ninelives/error.hpp"
#include "ninelives/recorder.hpp"

namespace {

using ninelives::Batch;
using ninelives::CarPart;
using ninelives::kControlLength;
using ninelives::kNozzleCount;
using ninelives::kRowLength;
using ninelives::Recorder;
using ninelives::RunSample;

constexpr std::size_t kCars = 3;

// A fresh folder under the system's temporary one, removed afterwards.
class Folder {
public:
    Folder() {
        const auto stamp = std::chrono::steady_clock::now().time_since_epoch().count();
        path_ = std::filesystem::temp_directory_path() /
                ("ninelives-recorder-" + std::to_string(stamp));
    }
    ~Folder() { std::filesystem::remove_all(path_); }
    Folder(const Folder&) = delete;
    Folder& operator=(const Folder&) = delete;

    const std::filesystem::path& path() const { return path_; }

    std::vector<std::string> files() const {
        std::vector<std::string> names;
        for (const auto& entry : std::filesystem::directory_iterator(path_)) {
            names.push_back(entry.path().filename().string());
        }
        std::sort(names.begin(), names.end());
        return names;
    }

private:
    std::filesystem::path path_;
};

// A batch being recorded, cars 0 and 2 as seeds 10 and 12.
struct Recording {
    Batch batch;
    Recorder recorder;
    std::vector<float> commands = std::vector<float>(kCars * ninelives::kCommandLength, 0.3F);
    std::array<bool, kCars> active{true, true, true};
    std::vector<float> rows = std::vector<float>(kCars * kRowLength);
    std::vector<float> control = std::vector<float>(kCars * kControlLength);

    Recording(const std::string& repo, const Folder& folder, std::size_t queue_records)
        : batch(check::repo_setup(repo), kCars, 2),
          recorder({folder.path(), kCars,
                    {{0, 10, batch.car(0).obstacles(), ""},
                     {2, 12, batch.car(2).obstacles(), ""}},
                    queue_records}) {}

    void step(const std::vector<ninelives::StepEvent>& events = {}) {
        batch.step(commands, active, rows, recorder.samples());
        recorder.push(active, control, events);
    }
};

void a_car_at_rest_is_held_up_by_its_tyres(const std::string& repo) {
    ninelives::Simulator sim(check::repo_setup(repo));
    check::step_for(sim, 600);
    RunSample sample;

    sim.sample(sample);

    ninelives::Vec3 force{};
    for (std::size_t i = 0; i < sample.contact_count; ++i) {
        const ninelives::GroundContact& contact = sample.contacts[i];
        check::that(contact.part >= CarPart::tyre_fl, "something but a tyre touches");
        for (std::size_t k = 0; k < 3; ++k) {
            force[k] += contact.force_n[k];
        }
    }
    const double weight_n =
        static_cast<double>(ninelives::parse_vehicle_config(check::repo_setup(repo).vehicle_toml)
                                .dry_mass_kg) *
        static_cast<double>(ninelives::kGravityMS2);
    check::that(sample.contact_count > 0, "no contacts");
    check::near(force[1], weight_n, 0.02 * weight_n, "upward force on the car");
    check::near(force[0], 0.0, 0.02 * weight_n, "forward force");
    check::near(force[2], 0.0, 0.02 * weight_n, "sideways force");
    check::near(sample.accelerometer_m_s2[1], 9.81, 0.05, "accelerometer at rest");
    const std::vector<ninelives::Obstacle> obstacles = sim.obstacles();
    check::that(obstacles.size() == 1 && obstacles.front().name == "ground" &&
                    obstacles.front().shape == ninelives::Shape::plane,
                "the only fixed obstacle is the ground plane");
}

void only_kept_runs_get_their_final_name(const std::string& repo) {
    const Folder folder;
    Recording recording(repo, folder, 64);
    for (int step = 0; step < 200; ++step) {
        recording.step();
    }
    check::that(folder.files() ==
                    std::vector<std::string>{"seed_10.mcap.partial", "seed_12.mcap.partial"},
                "an unfinished run has a final name");

    recording.recorder.finish({{12, {{"seed", "12"}}}});

    check::that(folder.files() == std::vector<std::string>{"seed_12.mcap"},
                "finishing did not keep exactly the chosen run");
    check::throws([&] { recording.step(); }, "already finished");
}

void a_full_queue_waits_and_counts(const std::string& repo) {
    const Folder folder;
    Recording recording(repo, folder, 1);
    for (int step = 0; step < 500; ++step) {
        recording.step();
    }

    check::that(recording.recorder.waits() > 0, "a queue of one never filled");
}

void an_unfinished_recording_leaves_nothing(const std::string& repo) {
    const Folder folder;
    {
        Recording recording(repo, folder, 64);
        for (int step = 0; step < 200; ++step) {
            recording.step();
        }
    }

    check::that(folder.files().empty(), "files were left behind");
}

// The largest file this process may write, restored afterwards.
class FileSizeLimit {
public:
    explicit FileSizeLimit(rlim_t bytes) {
        std::signal(SIGXFSZ, SIG_IGN);
        getrlimit(RLIMIT_FSIZE, &before_);
        const rlimit limit{bytes, before_.rlim_max};
        check::that(setrlimit(RLIMIT_FSIZE, &limit) == 0, "cannot limit the file size");
    }
    ~FileSizeLimit() { setrlimit(RLIMIT_FSIZE, &before_); }
    FileSizeLimit(const FileSizeLimit&) = delete;
    FileSizeLimit& operator=(const FileSizeLimit&) = delete;

private:
    rlimit before_{};
};

void a_full_disk_stops_the_recording_and_leaves_nothing(const std::string& repo) {
    // A queue of one keeps the stepping thread waiting on the writer when it fails.
    for (const std::size_t queue_records : {std::size_t{1}, std::size_t{4096}}) {
        const Folder folder;
        {
            Recording recording(repo, folder, queue_records);
            const FileSizeLimit limit(20'000);
            check::throws(
                [&] {
                    for (int step = 0; step < 3000; ++step) {
                        recording.step();
                    }
                    recording.recorder.finish({{10, {}}, {12, {}}});
                },
                "cannot write");
        }
        check::that(folder.files().empty(), "a failed recording left files");
    }
}

void bad_calls_are_refused(const std::string& repo) {
    const Folder folder;
    {
        Recording recording(repo, folder, 64);
        recording.step({{0, "\"AirborneStart\""}});
        check::throws(
            [&] { recording.step({{0, std::string(ninelives::kMaxEventBytes + 1, 'x')}}); },
            "bytes");
        check::throws(
            [&] {
                recording.step(std::vector<ninelives::StepEvent>(
                    ninelives::kMaxStepEvents + 1, {0, "\"Respawn\""}));
            },
            "events in one step");
        check::throws([&] { recording.recorder.finish({{11, {}}}); }, "not recorded");
        check::throws([&] { recording.step(); }, "already finished");
    }
    check::throws(
        [&] { Recorder recorder({folder.path(), 1, {{1, 0, {}, ""}}}); }, "cars of the batch");
    check::throws(
        [&] {
            Recorder recorder({folder.path(), 2, {{0, 7, {}, ""}, {1, 7, {}, ""}}});
        },
        "seed once");
    check::that(folder.files().empty(), "a refused recording left files");
    Recording first(repo, folder, 64);
    check::throws([&] { Recording second(repo, folder, 64); }, "already holds recordings");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(
        argc, argv,
        {{"a car at rest is held up by its tyres", a_car_at_rest_is_held_up_by_its_tyres},
         {"only kept runs get their final name", only_kept_runs_get_their_final_name},
         {"a full queue waits and counts", a_full_queue_waits_and_counts},
         {"an unfinished recording leaves nothing", an_unfinished_recording_leaves_nothing},
         {"a full disk stops the recording", a_full_disk_stops_the_recording_and_leaves_nothing},
         {"bad calls are refused", bad_calls_are_refused}});
}

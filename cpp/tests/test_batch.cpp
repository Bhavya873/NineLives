// The batch: rows that hold the car's state where the layout says, the same results on
// any number of threads, a reused car like a new one, no memory allocated while stepping,
// and clear errors.
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <new>
#include <string>
#include <string_view>
#include <vector>

#include "check.hpp"
#include "ninelives/batch.hpp"
#include "ninelives/error.hpp"

namespace {
std::atomic<std::size_t> allocations{0};
std::atomic<bool> counting{false};

void count_allocation() {
    if (counting.load()) {
        ++allocations;
    }
}

void* counted_mju_malloc(std::size_t size) {
    count_allocation();
    // MuJoCo wants 64-byte alignment.
    return std::aligned_alloc(64, (size + 63) / 64 * 64);
}
}  // namespace

void* operator new(std::size_t size) {
    count_allocation();
    if (void* memory = std::malloc(size == 0 ? 1 : size)) {
        return memory;
    }
    throw std::bad_alloc();
}
void operator delete(void* memory) noexcept { std::free(memory); }
void operator delete(void* memory, std::size_t) noexcept { std::free(memory); }

namespace {

using ninelives::Batch;
using ninelives::kNozzleCount;
using ninelives::kRowLength;
using ninelives::Pose;

constexpr std::size_t kCars = 11;
constexpr int kSteps = 600;

// A drop that differs by car: tilted, spinning and sliding, so cars land on wheels, sides
// and roofs.
Pose drop(std::size_t car) {
    const double angle = 0.6 * static_cast<double>(car);
    return {.position_m = {0.0, 3.0 + 0.5 * static_cast<double>(car % 4), 0.0},
            .rotation_xyzw = {std::sin(angle / 2.0), 0.0, 0.0, std::cos(angle / 2.0)},
            .linear_velocity_m_s = {static_cast<double>(car), 0.0, 1.0},
            .angular_velocity_rad_s = {0.5, 0.0, 0.3 * static_cast<double>(car % 3)}};
}

struct Flight {
    std::vector<float> throttles = std::vector<float>(kCars * kNozzleCount);
    std::array<bool, kCars> active{};
    std::vector<float> rows = std::vector<float>(kCars * kRowLength);

    void step(Batch& batch, int step) {
        for (std::size_t i = 0; i < throttles.size(); ++i) {
            throttles[i] = ((static_cast<std::size_t>(step) / 40 + i) % 5 == 0) ? 0.7F : 0.0F;
        }
        // One car sits out now and then.
        active.fill(true);
        active[static_cast<std::size_t>(step) % kCars] = step % 3 != 0;
        batch.step(throttles, active, rows);
    }
};

void place_all(Batch& batch) {
    for (std::size_t car = 0; car < batch.cars(); ++car) {
        batch.place(car, drop(car), 200.0F);
    }
}

// Every row of every step, resetting one car part way.
std::vector<float> record(Batch& batch) {
    place_all(batch);
    Flight flight;
    std::vector<float> all;
    for (int step = 0; step < kSteps; ++step) {
        if (step == kSteps / 2) {
            batch.place(2, drop(5), 100.0F);
        }
        flight.step(batch, step);
        all.insert(all.end(), flight.rows.begin(), flight.rows.end());
    }
    return all;
}

bool identical(const std::vector<float>& a, const std::vector<float>& b) {
    return a.size() == b.size() &&
           std::memcmp(a.data(), b.data(), a.size() * sizeof(float)) == 0;
}

void same_results_on_any_number_of_threads(const std::string& repo) {
    const auto setup = check::repo_setup(repo);
    Batch one(setup, kCars, 1);
    const std::vector<float> expected = record(one);

    for (const std::size_t threads : {std::size_t{3}, std::size_t{8}}) {
        Batch many(setup, kCars, threads);
        check::that(identical(record(many), expected),
                    "results changed on " + std::to_string(threads) + " threads");
        // The same cars flown again: nothing carries over from the first flight.
        check::that(identical(record(many), expected), "a reused batch flew differently");
    }
}

// The numbers of the row's field called `name`, found through the declared layout.
std::span<const float> field(std::span<const float> row, std::string_view name) {
    std::size_t start = 0;
    for (const auto& [declared, width] : ninelives::kRowFields) {
        if (declared == name) {
            return row.subspan(start, width);
        }
        start += width;
    }
    throw std::runtime_error("no row field " + std::string(name));
}

template <typename Values>
void holds(std::span<const float> row, std::string_view name, const Values& expected) {
    const std::span<const float> actual = field(row, name);
    check::that(actual.size() == expected.size(), std::string(name) + " has the wrong width");
    for (std::size_t i = 0; i < actual.size(); ++i) {
        check::that(actual[i] == static_cast<float>(expected[i]),
                    std::string(name) + "[" + std::to_string(i) + "] is not the car's");
    }
}

template <typename Values>
void near_all(std::span<const float> row, std::string_view name, const Values& expected,
              double tolerance) {
    const std::span<const float> actual = field(row, name);
    for (std::size_t i = 0; i < expected.size(); ++i) {
        check::near(actual[i], expected[i], tolerance,
                    std::string(name) + "[" + std::to_string(i) + "]");
    }
}

// A one-car batch and a lone simulator flown side by side from the same start.
struct Twin {
    Batch batch;
    ninelives::Simulator alone;
    ninelives::Controls controls;
    std::vector<float> row = std::vector<float>(kRowLength);

    Twin(const ninelives::SimulatorSetup& setup, const Pose& pose, float air_kg)
        : batch(setup, 1, 1), alone(setup) {
        batch.place(0, pose, air_kg);
        alone.reset(pose);
        alone.set_air_kg(air_kg);
    }

    // One step of both, then every field of the batch's row against the lone car.
    void step() {
        const std::array<bool, 1> active{true};
        const Pose before = alone.pose();
        batch.step(controls.throttles, active, row);
        alone.step(controls);
        const Pose pose = alone.pose();
        const ninelives::Sensors sensors = alone.sensors();
        holds(row, "position_m", pose.position_m);
        holds(row, "rotation_xyzw", pose.rotation_xyzw);
        holds(row, "linear_velocity_m_s", pose.linear_velocity_m_s);
        holds(row, "angular_velocity_rad_s", pose.angular_velocity_rad_s);
        holds(row, "linear_velocity_before_step_m_s", before.linear_velocity_m_s);
        holds(row, "angular_velocity_before_step_rad_s", before.angular_velocity_rad_s);
        holds(row, "wheel_contact", sensors.wheel_contact);
        holds(row, "suspension_m", sensors.suspension_m);
        holds(row, "valve_openings", alone.valves().effective());
        holds(row, "air_kg", std::array{alone.tank().air_kg()});
        holds(row, "air_used_kg", std::array{alone.tank().air_used_kg()});
        holds(row, "tank_idle_s", std::array{alone.tank().idle_s()});
        contacts_match();
    }

    void contacts_match() const {
        std::array<ninelives::BodyContact, ninelives::kMaxBodyContacts> contacts{};
        const std::size_t count = alone.body_contacts(contacts);
        holds(row, "contact_count", std::array{static_cast<double>(count)});
        std::vector<double> flat;
        for (const ninelives::BodyContact& contact : contacts) {
            flat.insert(flat.end(), contact.position_m.begin(), contact.position_m.end());
            flat.push_back(contact.distance_m);
            flat.push_back(contact.roof ? 1.0 : 0.0);
        }
        holds(row, "contacts", flat);
    }
};

void a_tumbling_car_is_written_field_by_field(const std::string& repo) {
    const Pose start{.position_m = {1.0, 30.0, -2.0},
                     .rotation_xyzw = {0.2, 0.3, 0.4, std::sqrt(1.0 - 0.29)},
                     .linear_velocity_m_s = {8.0, -4.0, 12.0},
                     .angular_velocity_rad_s = {1.5, -2.5, 3.5}};
    Twin twin(check::repo_setup(repo), start, 100.0F);
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        twin.controls.throttles[i] = 0.1F * static_cast<float>(i + 1);
    }

    twin.step();

    // Known without either simulator: one step barely moves the car off its placement.
    near_all(twin.row, "linear_velocity_before_step_m_s", start.linear_velocity_m_s, 1e-5);
    near_all(twin.row, "angular_velocity_before_step_rad_s", start.angular_velocity_rad_s, 1e-5);
    near_all(twin.row, "linear_velocity_m_s", start.linear_velocity_m_s, 0.5);
    near_all(twin.row, "angular_velocity_rad_s", start.angular_velocity_rad_s, 0.5);
    near_all(twin.row, "rotation_xyzw", start.rotation_xyzw, 0.05);
    near_all(twin.row, "position_m",
             std::array{1.0 + 8.0 / 120.0, 30.0 - 4.0 / 120.0, -2.0 + 12.0 / 120.0}, 0.01);
    const std::span<const float> valves = field(twin.row, "valve_openings");
    check::that(valves.front() > 0.0F && std::is_sorted(valves.begin(), valves.end()) &&
                    valves.front() < valves.back(),
                "the valves are not opening in the order of their throttles");
    const float air_kg = field(twin.row, "air_kg")[0];
    const float used_kg = field(twin.row, "air_used_kg")[0];
    check::that(used_kg > 0.0F, "no air was used");
    check::near(static_cast<double>(air_kg + used_kg), 100.0, 1e-3, "air left plus air used");

    for (int step = 0; step < 60; ++step) {
        twin.step();
    }
}

void a_grounded_car_reports_its_wheels_and_springs(const std::string& repo) {
    // Nose down 0.03 rad and right side down 0.02 rad, at the height where level wheels
    // just touch: only the front wheels reach the ground, the right one pushed in further.
    const double pitch = -0.03 / 2.0;
    const double roll = 0.02 / 2.0;
    const Pose start{.position_m = {0.0, 0.64, 0.0},
                     .rotation_xyzw = {std::cos(pitch) * std::sin(roll),
                                       std::sin(pitch) * std::sin(roll),
                                       std::sin(pitch) * std::cos(roll),
                                       std::cos(pitch) * std::cos(roll)}};
    Twin twin(check::repo_setup(repo), start, 100.0F);

    twin.step();

    near_all(twin.row, "wheel_contact", std::array{1.0, 1.0, 0.0, 0.0}, 0.0);
    near_all(twin.row, "tank_idle_s", std::array{static_cast<double>(ninelives::kPhysicsDtS)},
             1e-9);
    // The springs start uncompressed; a few steps later the front ones are pushed in.
    for (int step = 0; step < 8; ++step) {
        twin.step();
    }
    const std::span<const float> springs = field(twin.row, "suspension_m");
    check::that(springs[0] > 0.01F && springs[1] > springs[0] + 0.005F, "the front springs");
    check::near(springs[2], 0.0, 2e-3, "rear left spring");
    check::near(springs[3], 0.0, 2e-3, "rear right spring");

    for (int step = 0; step < 120; ++step) {
        twin.step();
    }
}

void a_car_on_its_roof_reports_the_contacts(const std::string& repo) {
    const Pose upside_down{.position_m = {0.0, 0.8, 0.0},
                           .rotation_xyzw = {1.0, 0.0, 0.0, 0.0}};
    Twin twin(check::repo_setup(repo), upside_down, 100.0F);
    for (int step = 0; step < 120 && field(twin.row, "contact_count")[0] == 0.0F; ++step) {
        twin.step();
    }

    check::that(field(twin.row, "contact_count")[0] > 0.0F, "the roof never touched");
    const std::span<const float> first = field(twin.row, "contacts").first(5);
    check::near(first[1], 0.0, 0.05, "contact height");
    check::near(first[3], 0.0, 0.05, "contact distance");
    check::that(first[4] == 1.0F, "the contact is not marked as the roof");
}

// A fast, spinning drop from up to 8 m, different for every number.
Pose violent_drop(int number) {
    const double turn = 0.37 * number;
    const double axis = 0.91 * number;
    return {.position_m = {0.0, 1.5 + 0.5 * (number % 14), 0.0},
            .rotation_xyzw = {std::sin(turn) * std::cos(axis), 0.0,
                              std::sin(turn) * std::sin(axis), std::cos(turn)},
            .linear_velocity_m_s = {static_cast<double>(number % 50), -(number % 31) * 1.0,
                                    (number % 21) - 10.0},
            .angular_velocity_rad_s = {(number % 13) - 6.0, (number % 7) - 3.0,
                                       (number % 17) - 8.0}};
}

// The figure behind `kArenaBytes`: printed, so the docs can quote it.
void violent_drops_leave_the_arena_mostly_empty(const std::string& repo) {
    ninelives::Simulator sim(check::repo_setup(repo));
    mjtSize most = 0;
    for (int number = 0; number < 3000; ++number) {
        sim.reset(violent_drop(number));
        check::step_for(sim, 240);
        most = std::max(most, sim.mujoco_data().maxuse_arena);
    }
    std::printf("      most arena used: %lld bytes\n", static_cast<long long>(most));
    check::that(static_cast<std::size_t>(most) < ninelives::kArenaBytes / 4,
                "a drop used a quarter of the arena");
}

void stepping_allocates_nothing(const std::string& repo) {
    mju_user_malloc = counted_mju_malloc;
    mju_user_free = std::free;
    {
        Batch batch(check::repo_setup(repo), kCars, 4);
        place_all(batch);
        Flight flight;
        // Sampling for a recording must allocate nothing either.
        std::vector<ninelives::RunSample> samples(kCars);
        flight.active.fill(true);
        counting = true;
        for (int step = 0; step < kSteps; ++step) {
            flight.step(batch, step);
            batch.step(flight.throttles, flight.active, flight.rows, samples);
        }
        counting = false;
    }
    mju_user_malloc = nullptr;
    mju_user_free = nullptr;
    check::that(allocations == 0,
                std::to_string(allocations.load()) + " allocations while stepping");
}

void bad_calls_are_refused(const std::string& repo) {
    const auto setup = check::repo_setup(repo);
    check::throws([&] { Batch batch(setup, 0, 1); }, "at least one car");
    check::throws([&] { Batch batch(setup, 1, 0); }, "one thread");
    Batch batch(setup, 3, 2);
    check::that(batch.threads() == 2, "threads");
    check::throws([&] { batch.place(3, drop(0), 1.0F); }, "no car 3");
    std::vector<float> throttles(3 * kNozzleCount);
    std::vector<float> rows(3 * kRowLength);
    const std::array<bool, 3> active{true, true, true};
    check::throws([&] { batch.step(throttles, active, std::span(rows).first(5)); },
                  "one row per car");
}

void a_car_that_breaks_is_named_and_the_others_still_step(const std::string& repo) {
    Batch batch(check::repo_setup(repo), 3, 2);
    batch.place(1, {.position_m = {0.0, 5.0, 0.0}, .linear_velocity_m_s = {1e12, 0.0, 0.0}},
                260.0F);
    const std::vector<float> throttles(3 * kNozzleCount);
    const std::array<bool, 3> active{true, true, true};
    std::vector<float> rows(3 * kRowLength);
    check::throws([&] { batch.step(throttles, active, rows); }, "car 1: the simulation broke");
    check::that(batch.car(0).time_s() > 0.0 && batch.car(2).time_s() > 0.0,
                "the other cars did not step");
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(argc, argv,
                      {{"same results on any number of threads", same_results_on_any_number_of_threads},
                       {"a tumbling car is written field by field", a_tumbling_car_is_written_field_by_field},
                       {"a grounded car reports its wheels and springs", a_grounded_car_reports_its_wheels_and_springs},
                       {"a car on its roof reports the contacts", a_car_on_its_roof_reports_the_contacts},
                       {"violent drops leave the arena mostly empty", violent_drops_leave_the_arena_mostly_empty},
                       {"stepping allocates nothing", stepping_allocates_nothing},
                       {"bad calls are refused", bad_calls_are_refused},
                       {"a broken car is named", a_car_that_breaks_is_named_and_the_others_still_step}});
}

// The batch: the same results on any number of threads, a reused car like a new one, no
// memory allocated while stepping, and clear errors.
#include <atomic>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <new>
#include <string>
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

void body_contacts_are_reported(const std::string& repo) {
    Batch batch(check::repo_setup(repo), 1, 1);
    // Upside down, just above the ground.
    batch.place(0, {.position_m = {0.0, 0.8, 0.0}, .rotation_xyzw = {1.0, 0.0, 0.0, 0.0}}, 260.0F);
    const std::array<float, kNozzleCount> throttles{};
    const std::array<bool, 1> active{true};
    std::vector<float> row(kRowLength);
    std::size_t roof_points = 0;
    for (int step = 0; step < 120 && roof_points == 0; ++step) {
        batch.step(throttles, active, row);
        const std::size_t contacts = kRowLength - ninelives::kMaxBodyContacts * 5;
        const auto count = static_cast<std::size_t>(row[contacts - 1]);
        for (std::size_t i = 0; i < count; ++i) {
            roof_points += row[contacts + 5 * i + 4] == 1.0F ? 1 : 0;
        }
    }
    check::that(roof_points > 0, "the roof never touched");
}

void stepping_allocates_nothing(const std::string& repo) {
    mju_user_malloc = counted_mju_malloc;
    mju_user_free = std::free;
    {
        Batch batch(check::repo_setup(repo), kCars, 4);
        place_all(batch);
        Flight flight;
        counting = true;
        for (int step = 0; step < kSteps; ++step) {
            flight.step(batch, step);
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
                       {"body and roof contacts are reported", body_contacts_are_reported},
                       {"stepping allocates nothing", stepping_allocates_nothing},
                       {"bad calls are refused", bad_calls_are_refused},
                       {"a broken car is named", a_car_that_breaks_is_named_and_the_others_still_step}});
}

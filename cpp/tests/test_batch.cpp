// The batch: rows that hold the car's state where the layout says, the same results on
// any number of threads, a reused car like a new one, a course that only its own car
// feels, the pedal, steer and push of a command against hand-worked values, no memory
// allocated while stepping, and clear errors.
#include <algorithm>
#include <atomic>
#include <cstdint>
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
#include "hits.hpp"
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
// Not inlined: GCC would see free() given memory from operator new and call it a mismatch.
[[gnu::noinline]] void operator delete(void* memory) noexcept { std::free(memory); }
[[gnu::noinline]] void operator delete(void* memory, std::size_t) noexcept { std::free(memory); }

namespace {

using ninelives::Batch;
using ninelives::kCommandLength;
using ninelives::kNozzleCount;
using ninelives::kRowLength;
using ninelives::Pose;
using ninelives::Quat;
using ninelives::Solid;
using ninelives::Vec3;

// Where the pedal, the steering and the push sit in a command.
constexpr std::size_t kPedal = kNozzleCount;
constexpr std::size_t kSteer = kPedal + 1;
constexpr std::size_t kImpulse = kSteer + 1;
constexpr std::size_t kAngularImpulse = kImpulse + 3;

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
    std::vector<float> commands = std::vector<float>(kCars * kCommandLength);
    std::array<bool, kCars> active{};
    std::vector<float> rows = std::vector<float>(kCars * kRowLength);

    void step(Batch& batch, int step) {
        const std::size_t phase = static_cast<std::size_t>(step) / 40;
        for (std::size_t car = 0; car < kCars; ++car) {
            float* command = commands.data() + car * kCommandLength;
            for (std::size_t i = 0; i < kNozzleCount; ++i) {
                command[i] = ((phase + car * kNozzleCount + i) % 5 == 0) ? 0.7F : 0.0F;
            }
            command[kPedal] = phase % 2 == 0 ? 1.0F : -1.0F;
            command[kSteer] = car % 2 == 0 ? 0.5F : -0.5F;
        }
        // One car sits out now and then.
        active.fill(true);
        active[static_cast<std::size_t>(step) % kCars] = step % 3 != 0;
        batch.step(commands, active, rows);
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
    std::vector<float> command = std::vector<float>(kCommandLength);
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
        std::copy(controls.throttles.begin(), controls.throttles.end(), command.begin());
        command[kPedal] = static_cast<float>(controls.pedal);
        command[kSteer] = static_cast<float>(controls.steer);
        batch.step(command, active, row);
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
            flat.insert(flat.end(), contact.normal.begin(), contact.normal.end());
            flat.push_back(contact.solid ? 1.0 : 0.0);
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

    twin.controls.pedal = 0.5;
    twin.controls.steer = -0.25;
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
    const std::span<const float> first = field(twin.row, "contacts").first(9);
    check::near(first[1], 0.0, 0.05, "contact height");
    check::near(first[3], 0.0, 0.05, "contact distance");
    check::that(first[4] == 1.0F, "the contact is not marked as the roof");
    check::near(first[5], 0.0, 1e-6, "normal x");
    check::near(first[6], -1.0, 1e-6, "normal y: from the car down into the ground");
    check::near(first[7], 0.0, 1e-6, "normal z");
}

// The game's 12 m, 18 degree ramp, its foot at x = 8 m, 8 m wide.
std::vector<Solid> ramp_at_8_m() {
    std::vector<Solid> pieces =
        hard_hits::slope_pieces(hard_hits::curved_profile(12.0, 18.0), -4.0, 4.0);
    for (Solid& piece : pieces) {
        for (Vec3& point : std::get<ninelives::Hull>(piece).points_m) {
            point[0] += 8.0;
        }
    }
    return pieces;
}

// A block 1 m high under the start.
std::vector<Solid> box_under_the_start() {
    return {ninelives::Box{.centre_m = {0.0, 0.5, 0.0}, .half_size_m = {4.0, 0.5, 3.0}}};
}

// Three cars dropped from the same place and then driven forward, car 1 with `course` in
// its world. Every row of every step, car by car.
std::array<std::vector<float>, 3> drive_three(const std::string& repo,
                                              const std::vector<Solid>& course, int steps) {
    Batch batch(check::repo_setup(repo), 3, 2);
    for (std::size_t car = 0; car < 3; ++car) {
        const std::span<const Solid> solids =
            car == 1 ? std::span<const Solid>(course) : std::span<const Solid>{};
        batch.place(car, {.position_m = {0.0, 2.0, 0.0}}, 260.0F, std::nullopt, solids);
    }
    check::that(batch.car(1).obstacles().size() == 1 + course.size(), "the car's obstacles");
    std::vector<float> commands(3 * kCommandLength);
    std::vector<float> rows(3 * kRowLength);
    const std::array<bool, 3> active{true, true, true};
    std::array<std::vector<float>, 3> flown;
    for (int step = 0; step < steps; ++step) {
        for (std::size_t car = 0; car < 3; ++car) {
            commands[car * kCommandLength + kPedal] = step < 240 ? 0.0F : 0.5F;
        }
        batch.step(commands, active, rows);
        for (std::size_t car = 0; car < 3; ++car) {
            const auto begin = rows.begin() + static_cast<std::ptrdiff_t>(car * kRowLength);
            flown[car].insert(flown[car].end(), begin, begin + kRowLength);
        }
    }
    return flown;
}

// The car's height in each of the rows of a flight.
std::vector<float> heights(const std::vector<float>& flight) {
    std::vector<float> all;
    for (std::size_t at = 0; at < flight.size(); at += kRowLength) {
        all.push_back(flight[at + 1]);
    }
    return all;
}

void a_box_holds_up_only_its_own_car(const std::string& repo) {
    constexpr int kSettled = 240;
    const auto flat = drive_three(repo, {}, kSettled);
    const auto boxed = drive_three(repo, box_under_the_start(), kSettled);

    check::that(identical(boxed[0], flat[0]) && identical(boxed[2], flat[2]),
                "another car felt the box");
    const float ground_m = heights(flat[1]).back();
    check::near(heights(boxed[1]).back(), ground_m + 1.0, 2e-3,
                "the car's height at rest on the box");
}

void a_ramp_lifts_only_the_car_that_drives_up_it(const std::string& repo) {
    constexpr int kDriven = 600;
    const auto flat = drive_three(repo, {}, kDriven);
    const auto ramped = drive_three(repo, ramp_at_8_m(), kDriven);

    check::that(identical(ramped[0], flat[0]) && identical(ramped[2], flat[2]),
                "another car felt the ramp");
    const std::vector<float> up = heights(ramped[1]);
    const std::vector<float> level = heights(flat[1]);
    const float highest_m = *std::max_element(up.begin() + 240, up.end());
    // The lip is over 2 m up.
    check::that(highest_m > level.back() + 1.5F,
                "the car did not climb: " + std::to_string(highest_m));
    check::near(level.back(), level[239], 0.05, "the flat car stays at its rest height");
}

// A car put back on flat ground flies as one that never had a course.
void a_course_is_gone_at_the_next_placement(const std::string& repo) {
    Batch fresh(check::repo_setup(repo), kCars, 2);
    const std::vector<float> expected = record(fresh);
    Batch used(check::repo_setup(repo), kCars, 2);
    const std::vector<Solid> ramp = ramp_at_8_m();
    for (std::size_t car = 0; car < kCars; ++car) {
        used.place(car, drop(car), 200.0F, std::nullopt, ramp);
    }
    Flight flight;
    for (int step = 0; step < 120; ++step) {
        flight.step(used, step);
    }

    check::that(identical(record(used), expected), "something of the course stayed");
    check::that(used.car(0).obstacles().size() == 1, "solids after the reset");
}

// A wall in front of a car is touched with a level normal pointing into the wall.
void a_contact_with_a_wall_gives_its_normal(const std::string& repo) {
    const std::vector<Solid> wall = {
        ninelives::Box{.centre_m = {5.0, 2.0, 0.0}, .half_size_m = {0.5, 2.0, 4.0}}};
    ninelives::Simulator sim(check::repo_setup(repo));
    sim.reset({.position_m = {0.0, 0.7, 0.0}, .linear_velocity_m_s = {10.0, 0.0, 0.0}},
              std::nullopt, wall);
    std::array<ninelives::BodyContact, ninelives::kMaxBodyContacts> contacts{};
    std::size_t count = 0;
    for (int step = 0; step < 120 && count == 0; ++step) {
        sim.step({});
        count = sim.body_contacts(contacts);
    }

    check::that(count > 0, "the car never reached the wall");
    check::near(contacts[0].normal[0], 1.0, 1e-3, "normal x");
    check::near(contacts[0].normal[1], 0.0, 1e-3, "normal y");
}

// The repo's car with no air resistance, one second after it was set down.
ninelives::Simulator settled(const ninelives::SimulatorSetup& setup) {
    ninelives::Simulator sim(setup);
    check::step_for(sim, 120);
    return sim;
}

// A quarter pedal is below what the tyres can grip, so each wheel pushes a quarter of
// 7,200 N (vehicle.toml [drive]). The push also has to spin up the four wheels, each of
// 1.42766 kg m2 on a radius of 0.34 m: a = 7200 / (1800 + 4 * 1.42766 / 0.34^2).
void the_pedal_speeds_the_car_up_as_worked_out(const std::string& repo) {
    ninelives::Simulator sim = settled(check::no_air(repo));
    const double before_m_s = sim.pose().linear_velocity_m_s[0];
    check::step_for(sim, 120, {.pedal = 0.25});

    const double expected_m_s = 7200.0 / (1800.0 + 4.0 * 1.42766 / (0.34 * 0.34));
    check::near(sim.pose().linear_velocity_m_s[0] - before_m_s, expected_m_s,
                0.02 * expected_m_s, "speed gained in one second");
}

// Slow turns follow the geometry: yaw rate = speed * tan(wheel angle) / wheelbase, the
// axles 2.6 m apart. The knuckles are held softly and settle a little short of the angle
// asked for, so the angle is the one they reached. Positive is left.
void steering_turns_the_car_as_worked_out(const std::string& repo) {
    for (const double steer : {0.2, -0.2}) {
        ninelives::Simulator sim(check::no_air(repo));
        sim.reset({.position_m = {0.0, 0.6, 0.0},
                   .linear_velocity_m_s = {4.0, 0.0, 0.0},
                   .wheel_spin_rad_s = 4.0 / 0.34});
        check::step_for(sim, 180, {.steer = steer});

        const ninelives::CarIds& ids = sim.model().ids();
        const double angle_rad = 0.5 * (sim.mujoco_data().qpos[ids.steering_qpos[0]] +
                                        sim.mujoco_data().qpos[ids.steering_qpos[1]]);
        const ninelives::CarState state = sim.car_state();
        const double speed_m_s = state.linear_velocity_body_m_s[0];
        const double expected_rad_s = speed_m_s * std::tan(angle_rad) / 2.6;
        // The command at that speed is 0.096 rad (vehicle.toml [steering]).
        check::near(angle_rad, steer * (0.5 - 0.25 * speed_m_s / 50.0), 0.015, "wheel angle");
        check::near(state.angular_velocity_body_rad_s[1], expected_rad_s,
                    0.03 * std::abs(expected_rad_s), "yaw rate");
    }
}

// Spinning up four wheels of 1.42766 kg m2 and 0.34 m radius takes momentum from the car:
// placed with them still at 20 m/s it keeps 20 * 1800 / (1800 + 49.4) = 19.47 m/s. Rolling
// resistance, 720 N, then takes 0.19 m/s in half a second from either.
void wheels_placed_rolling_do_not_skid(const std::string& repo) {
    const auto speed_after_placing = [&](double wheel_spin_rad_s) {
        ninelives::Simulator sim(check::no_air(repo));
        sim.reset({.position_m = {0.0, 0.6, 0.0},
                   .linear_velocity_m_s = {20.0, 0.0, 0.0},
                   .wheel_spin_rad_s = wheel_spin_rad_s});
        check::step_for(sim, 60);
        return sim.pose().linear_velocity_m_s[0];
    };

    const double mass_kg = 1800.0 + 4.0 * 1.42766 / (0.34 * 0.34);
    const double resisted_m_s = 0.5 * 720.0 / mass_kg;
    check::near(speed_after_placing(20.0 / 0.34), 20.0 - resisted_m_s, 0.06, "rolling");
    check::near(speed_after_placing(0.0), 20.0 * 1800.0 / mass_kg - resisted_m_s, 0.1,
                "placed still");
}

// The front flip plate at strength 1 (configs/pieces.json) on the plain car, 1,800 kg with
// a pitch inertia of 2,900 kg m2: 9,000 N s up is +5 m/s, and -9,000 N m s about the
// side axis is -3.10 rad/s. The step it starts then takes g / 120 off the climb.
void a_push_changes_speed_and_spin_as_worked_out(const std::string& repo) {
    Batch batch(check::no_air(repo), 1, 1);
    batch.place(0, {.position_m = {0.0, 20.0, 0.0}}, 260.0F);
    std::vector<float> command(kCommandLength);
    command[kImpulse + 1] = 9000.0F;
    command[kAngularImpulse + 2] = -9000.0F;
    std::vector<float> row(kRowLength);
    const std::array<bool, 1> active{true};

    batch.step(command, active, row);

    const double up_m_s = 9000.0 / 1800.0;
    const double pitch_rad_s = -9000.0 / 2900.0;
    near_all(row, "linear_velocity_before_step_m_s", Vec3{0.0, up_m_s, 0.0}, 1e-3);
    near_all(row, "angular_velocity_before_step_rad_s", Vec3{0.0, 0.0, pitch_rad_s}, 2e-3);
    near_all(row, "linear_velocity_m_s", Vec3{0.0, up_m_s - 9.81 / 120.0, 0.0}, 2e-3);
    near_all(row, "angular_velocity_rad_s", Vec3{0.0, 0.0, pitch_rad_s}, 5e-3);

    // Once only: the next step has no push and only gravity acts.
    command.assign(kCommandLength, 0.0F);
    batch.step(command, active, row);
    near_all(row, "linear_velocity_m_s", Vec3{0.0, up_m_s - 2.0 * 9.81 / 120.0, 0.0}, 5e-3);
}

Vec3 rotated(const Quat& q, const Vec3& v) {
    const Vec3 t = {2.0 * (q[1] * v[2] - q[2] * v[1]), 2.0 * (q[2] * v[0] - q[0] * v[2]),
                    2.0 * (q[0] * v[1] - q[1] * v[0])};
    return {v[0] + q[3] * t[0] + q[1] * t[2] - q[2] * t[1],
            v[1] + q[3] * t[1] + q[2] * t[0] - q[0] * t[2],
            v[2] + q[3] * t[2] + q[0] * t[1] - q[1] * t[0]};
}

// A tilted car of another mass, inertia and centre of mass: the push moves its centre of
// mass by J / m and turns it by R I^-1 R^T L.
void a_push_on_a_tilted_drawn_car_keeps_to_its_axes(const std::string& repo) {
    ninelives::Simulator sim(check::repo_setup(repo));
    ninelives::DrawnCar car = sim.current_car();
    car.mass_kg = 1500.0F;
    car.center_of_mass_m = {0.08F, -0.05F, 0.03F};
    car.inertia_kg_m2 = {700.0F, 3000.0F, 2500.0F};
    const Quat rotation = {0.2, 0.3, 0.4, std::sqrt(1.0 - 0.29)};
    sim.reset({.position_m = {0.0, 20.0, 0.0},
               .rotation_xyzw = rotation,
               .linear_velocity_m_s = {1.0, 2.0, 3.0},
               .angular_velocity_rad_s = {0.5, -0.4, 0.3}},
              car);
    const Vec3 impulse = {1000.0, 2000.0, -500.0};
    const Vec3 angular = {700.0, -300.0, 900.0};

    sim.push(impulse, angular);

    const Quat back = {-rotation[0], -rotation[1], -rotation[2], rotation[3]};
    const Vec3 local = rotated(back, angular);
    const Vec3 spin_change =
        rotated(rotation, {local[0] / 700.0, local[1] / 3000.0, local[2] / 2500.0});
    const ninelives::Pose pose = sim.pose();
    const Vec3 speed = {1.0, 2.0, 3.0};
    const Vec3 spin = {0.5, -0.4, 0.3};
    for (std::size_t k = 0; k < 3; ++k) {
        check::near(pose.linear_velocity_m_s[k], speed[k] + impulse[k] / 1500.0, 1e-6,
                    "speed " + std::to_string(k));
        check::near(pose.angular_velocity_rad_s[k], spin[k] + spin_change[k], 1e-5,
                    "spin " + std::to_string(k));
    }
}

// The violent drops are numbered. A seed picks which stretch of kViolentDrops numbers is
// flown, so no two seeds share a drop and seed 0 flies the first stretch.
constexpr int kViolentDrops = 3000;
// Large enough for a date as a seed, small enough that a drop's number stays exact.
constexpr std::int64_t kMaxSeed = 99'999'999;

// NINELIVES_TEST_SEED as a number; unset or empty is 0.
std::int64_t seed_from(const char* text) {
    const std::string_view digits = text == nullptr ? "" : text;
    std::int64_t seed = 0;
    for (const char digit : digits) {
        if (digit < '0' || digit > '9' || seed > kMaxSeed / 10) {
            throw std::runtime_error("NINELIVES_TEST_SEED must be a whole number from 0 to " +
                                     std::to_string(kMaxSeed) + ", not \"" + std::string(digits) +
                                     "\"");
        }
        seed = seed * 10 + (digit - '0');
    }
    return seed;
}

Pose violent_drop(std::int64_t seed, int index) {
    const std::int64_t number = seed * kViolentDrops + index;
    const double turn = 0.37 * static_cast<double>(number);
    const double axis = 0.91 * static_cast<double>(number);
    return {.position_m = {0.0, 1.5 + 0.5 * static_cast<double>(number % 14), 0.0},
            .rotation_xyzw = {std::sin(turn) * std::cos(axis), 0.0,
                              std::sin(turn) * std::sin(axis), std::cos(turn)},
            .linear_velocity_m_s = {static_cast<double>(number % 50),
                                    static_cast<double>(-(number % 31)),
                                    static_cast<double>(number % 21) - 10.0},
            .angular_velocity_rad_s = {static_cast<double>(number % 13) - 6.0,
                                       static_cast<double>(number % 7) - 3.0,
                                       static_cast<double>(number % 17) - 8.0}};
}

// Runs `flights` with the seed of this run. The seed and how to repeat it are printed first,
// since a sanitizer stops the program before any failure message, and added to a failure.
template <typename Flights>
void with_test_seed(Flights flights) {
    static const std::int64_t seed = seed_from(std::getenv("NINELIVES_TEST_SEED"));
    const std::string repeat = "NINELIVES_TEST_SEED=" + std::to_string(seed) +
                               " scripts/check.sh --step cpp-sanitize";
    std::printf("      seed %lld, repeat: %s\n", static_cast<long long>(seed), repeat.c_str());
    std::fflush(stdout);
    try {
        flights(seed);
    } catch (const std::exception& error) {
        throw std::runtime_error(std::string(error.what()) + "\n      repeat: " + repeat);
    }
}

// The figure behind `kArenaBytes`: printed, so the docs can quote it.
void violent_drops_leave_the_arena_mostly_empty(const std::string& repo) {
    with_test_seed([&](std::int64_t seed) {
        ninelives::Simulator sim(check::repo_setup(repo));
        mjtSize most = 0;
        for (int index = 0; index < kViolentDrops; ++index) {
            sim.reset(violent_drop(seed, index));
            check::step_for(sim, 240);
            most = std::max(most, sim.mujoco_data().maxuse_arena);
        }
        std::printf("      most arena used: %lld bytes\n", static_cast<long long>(most));
        check::that(static_cast<std::size_t>(most) < ninelives::kArenaBytes / 4,
                    "a drop used a quarter of the arena");
    });
}

// The same drops over a ramp and a box, which give more contacts. Printed for the docs.
void violent_drops_on_a_course_stay_within_the_limits(const std::string& repo) {
    with_test_seed([&](std::int64_t seed) {
        std::vector<Solid> course = ramp_at_8_m();
        course.push_back(box_under_the_start().front());
        ninelives::Simulator sim(check::repo_setup(repo));
        std::array<ninelives::BodyContact, ninelives::kMaxBodyContacts> contacts{};
        mjtSize most_bytes = 0;
        std::size_t most_contacts = 0;
        for (int index = 0; index < kViolentDrops; ++index) {
            sim.reset(violent_drop(seed, index), std::nullopt, course);
            for (int step = 0; step < 240; ++step) {
                sim.step({});
                most_contacts = std::max(most_contacts, sim.body_contacts(contacts));
            }
            most_bytes = std::max(most_bytes, sim.mujoco_data().maxuse_arena);
        }
        std::printf("      on a course: most arena %lld bytes, most body contacts %zu\n",
                    static_cast<long long>(most_bytes), most_contacts);
        check::that(static_cast<std::size_t>(most_bytes) < ninelives::kArenaBytes / 4,
                    "a drop used a quarter of the arena");
    });
}

bool same_drop(const Pose& a, const Pose& b) {
    return a.position_m == b.position_m && a.rotation_xyzw == b.rotation_xyzw &&
           a.linear_velocity_m_s == b.linear_velocity_m_s &&
           a.angular_velocity_rad_s == b.angular_velocity_rad_s;
}

void a_seed_picks_the_violent_drops(const std::string&) {
    check::that(seed_from(nullptr) == 0 && seed_from("") == 0, "no seed is not seed 0");
    check::that(seed_from("20261231") == 20261231, "a date is not read as a seed");
    check::that(seed_from("99999999") == kMaxSeed, "the largest seed is refused");
    for (const char* bad : {"-1", "1.5", "12a", " 1", "100000000", "99999999999999999999"}) {
        check::throws([&] { seed_from(bad); }, "NINELIVES_TEST_SEED must be a whole number");
    }
    for (const int index : {0, 1234, kViolentDrops - 1}) {
        check::that(same_drop(violent_drop(7, index), violent_drop(7, index)),
                    "one seed gave two drops");
        check::that(!same_drop(violent_drop(7, index), violent_drop(8, index)),
                    "two seeds gave one drop");
    }
    // Seed 0 is drop number `index`, as before there were seeds: values worked out for
    // number 1234.
    const Pose first_stretch = violent_drop(0, 1234);
    check::near(first_stretch.position_m[1], 2.5, 0.0, "height");
    check::near(first_stretch.rotation_xyzw[3], std::cos(0.37 * 1234), 0.0, "turn");
    check::near(first_stretch.linear_velocity_m_s[0], 34.0, 0.0, "velocity x");
    check::near(first_stretch.linear_velocity_m_s[1], -25.0, 0.0, "velocity y");
    check::near(first_stretch.linear_velocity_m_s[2], 6.0, 0.0, "velocity z");
    check::near(first_stretch.angular_velocity_rad_s[0], 6.0, 0.0, "spin x");
    check::near(first_stretch.angular_velocity_rad_s[1], -1.0, 0.0, "spin y");
    check::near(first_stretch.angular_velocity_rad_s[2], 2.0, 0.0, "spin z");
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
        // Placing on a course compiles a model, which allocates; stepping there must not.
        batch.place(1, drop(1), 200.0F, std::nullopt, ramp_at_8_m());
        std::vector<float> pushed(kCars * kCommandLength);
        pushed[kImpulse + 1] = 100.0F;
        counting = true;
        for (int step = 0; step < kSteps; ++step) {
            flight.step(batch, step);
            batch.step(flight.commands, flight.active, flight.rows, samples);
            batch.step(pushed, flight.active, flight.rows);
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
    std::vector<float> commands(3 * kCommandLength);
    std::vector<float> rows(3 * kRowLength);
    const std::array<bool, 3> active{true, true, true};
    check::throws([&] { batch.step(commands, active, std::span(rows).first(5)); },
                  "one row per car");
    const std::vector<Solid> flat_box = {ninelives::Box{.half_size_m = {1.0, 0.0, 1.0}}};
    check::throws([&] { batch.place(0, drop(0), 1.0F, std::nullopt, flat_box); },
                  "car 0: course_0: a box needs");
    commands[kImpulse] = std::numeric_limits<float>::infinity();
    check::throws([&] { batch.step(commands, active, rows); }, "car 0: impulse_n_s");
}

void a_car_that_breaks_is_named_and_the_others_still_step(const std::string& repo) {
    Batch batch(check::repo_setup(repo), 3, 2);
    batch.place(1, {.position_m = {0.0, 5.0, 0.0}, .linear_velocity_m_s = {1e12, 0.0, 0.0}},
                260.0F);
    const std::vector<float> commands(3 * kCommandLength);
    const std::array<bool, 3> active{true, true, true};
    std::vector<float> rows(3 * kRowLength);
    check::throws([&] { batch.step(commands, active, rows); }, "car 1: the simulation broke");
    check::that(batch.car(0).time_s() > 0.0 && batch.car(2).time_s() > 0.0,
                "the other cars did not step");
}

// Every row of `steps` steps of `cars` dropped cars, with car `broken` placed at a speed
// MuJoCo refuses halfway; `faults` gets the reported cars.
std::vector<float> drop_and_break(const std::string& repo, std::size_t threads,
                                  std::optional<std::size_t> broken,
                                  std::vector<ninelives::CarFault>& faults) {
    constexpr int kHalf = 30;
    Batch batch(check::repo_setup(repo), kCars, threads);
    for (std::size_t car = 0; car < kCars; ++car) {
        batch.place(car, drop(car), 200.0F);
    }
    std::vector<float> commands(kCars * kCommandLength);
    std::vector<float> rows(kCars * kRowLength);
    std::array<bool, kCars> active{};
    active.fill(true);
    std::vector<float> flown;
    for (int step = 0; step < 2 * kHalf; ++step) {
        if (step == kHalf && broken) {
            batch.place(*broken, {.position_m = {0.0, 5.0, 0.0},
                                  .linear_velocity_m_s = {1e12, 0.0, 0.0}},
                        200.0F);
        }
        const auto found = batch.step_isolating_faults(commands, active, rows);
        faults.insert(faults.end(), found.begin(), found.end());
        for (const ninelives::CarFault& fault : found) {
            active[fault.car] = false;
        }
        flown.insert(flown.end(), rows.begin(), rows.end());
    }
    return flown;
}

void a_broken_car_leaves_the_others_as_they_were(const std::string& repo) {
    constexpr std::size_t kBroken = 4;
    std::vector<ninelives::CarFault> none;
    const std::vector<float> whole = drop_and_break(repo, 1, std::nullopt, none);
    check::that(none.empty(), "a car broke by itself");
    for (const std::size_t threads : {std::size_t{1}, std::size_t{8}}) {
        std::vector<ninelives::CarFault> faults;
        const std::vector<float> flown = drop_and_break(repo, threads, kBroken, faults);

        check::that(faults.size() == 1 && faults[0].car == kBroken, "one fault, of that car");
        check::that(faults[0].warning == mjWARN_BADQVEL, "the warning number");
        check::that(faults[0].message.find("car 4: the simulation broke") == 0,
                    faults[0].message);
        for (std::size_t at = 0; at < whole.size(); at += kRowLength) {
            const std::size_t car = (at / kRowLength) % kCars;
            const std::size_t step = at / (kCars * kRowLength);
            const std::span<const float> row = std::span(flown).subspan(at, kRowLength);
            if (car != kBroken) {
                check::that(std::ranges::equal(row, std::span(whole).subspan(at, kRowLength)),
                            "car " + std::to_string(car) + " felt the fault");
            } else if (step >= 30) {
                check::that(std::all_of(row.begin(), row.end(),
                                        [](float value) { return value == 0.0F; }),
                            "a broken car's row is not zero");
            }
        }
    }
}

}  // namespace

int main(int argc, char** argv) {
    return check::run(argc, argv,
                      {{"same results on any number of threads", same_results_on_any_number_of_threads},
                       {"a tumbling car is written field by field", a_tumbling_car_is_written_field_by_field},
                       {"a grounded car reports its wheels and springs", a_grounded_car_reports_its_wheels_and_springs},
                       {"a car on its roof reports the contacts", a_car_on_its_roof_reports_the_contacts},
                       {"violent drops leave the arena mostly empty", violent_drops_leave_the_arena_mostly_empty},
                       {"violent drops on a course stay within the limits", violent_drops_on_a_course_stay_within_the_limits},
                       {"a seed picks the violent drops", a_seed_picks_the_violent_drops},
                       {"a box holds up only its own car", a_box_holds_up_only_its_own_car},
                       {"a ramp lifts only the car that drives up it", a_ramp_lifts_only_the_car_that_drives_up_it},
                       {"a course is gone at the next placement", a_course_is_gone_at_the_next_placement},
                       {"a contact with a wall gives its normal", a_contact_with_a_wall_gives_its_normal},
                       {"the pedal speeds the car up as worked out", the_pedal_speeds_the_car_up_as_worked_out},
                       {"steering turns the car as worked out", steering_turns_the_car_as_worked_out},
                       {"wheels placed rolling do not skid", wheels_placed_rolling_do_not_skid},
                       {"a push changes speed and spin as worked out", a_push_changes_speed_and_spin_as_worked_out},
                       {"a push on a tilted drawn car keeps to its axes", a_push_on_a_tilted_drawn_car_keeps_to_its_axes},
                       {"stepping allocates nothing", stepping_allocates_nothing},
                       {"bad calls are refused", bad_calls_are_refused},
                       {"a broken car is named", a_car_that_breaks_is_named_and_the_others_still_step},
                       {"a broken car leaves the others as they were", a_broken_car_leaves_the_others_as_they_were}});
}

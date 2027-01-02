#include "ninelives/batch.hpp"

#include <algorithm>
#include <string>

#include "ninelives/error.hpp"

namespace ninelives {
namespace {

// Writes values one after another into a car's row.
class RowWriter {
public:
    explicit RowWriter(float* next) : next_(next) {}

    void put(double value) { *next_++ = static_cast<float>(value); }

    template <typename Values>
    void put_all(const Values& values) {
        for (const auto value : values) {
            put(static_cast<double>(value));
        }
    }

private:
    float* next_;
};

void write_row(const Simulator& sim, const Pose& before, float* row) {
    const Pose pose = sim.pose();
    const Sensors sensors = sim.sensors();
    std::array<BodyContact, kMaxBodyContacts> contacts{};
    const std::size_t count = sim.body_contacts(contacts);

    RowWriter writer(row);
    writer.put_all(pose.position_m);
    writer.put_all(pose.rotation_xyzw);
    writer.put_all(pose.linear_velocity_m_s);
    writer.put_all(pose.angular_velocity_rad_s);
    writer.put_all(before.linear_velocity_m_s);
    writer.put_all(before.angular_velocity_rad_s);
    writer.put_all(sensors.wheel_contact);
    writer.put_all(sensors.suspension_m);
    writer.put_all(sim.valves().effective());
    writer.put(sim.tank().air_kg());
    writer.put(sim.tank().air_used_kg());
    writer.put(sim.tank().idle_s());
    writer.put(static_cast<double>(count));
    for (const BodyContact& contact : contacts) {
        writer.put_all(contact.position_m);
        writer.put(contact.distance_m);
        writer.put(contact.roof ? 1.0 : 0.0);
        writer.put_all(contact.normal);
        writer.put(contact.solid ? 1.0 : 0.0);
    }
}

constexpr std::size_t kChunksPerThread = 8;

std::size_t checked_threads(std::size_t cars, std::size_t threads) {
    if (cars == 0 || threads == 0) {
        throw Error("a batch needs at least one car and one thread");
    }
    return std::min(cars, threads);
}

}  // namespace

Batch::Batch(const SimulatorSetup& setup, std::size_t cars, std::size_t threads)
    : pool_(checked_threads(cars, threads)), reports_(pool_.blocks()) {
    // A few chunks per thread: small enough to even out, large enough to rarely meet.
    chunk_ = std::max<std::size_t>(1, cars / (pool_.blocks() * kChunksPerThread));
    // The URDF is compiled once; the other cars copy that model.
    cars_.reserve(cars);
    cars_.push_back(std::make_unique<Simulator>(setup));
    while (cars_.size() < cars) {
        cars_.push_back(std::make_unique<Simulator>(*cars_.front()));
    }
}

void Batch::place(std::size_t car, const Pose& pose, float air_kg,
                  const std::optional<DrawnCar>& drawn, std::span<const Solid> course,
                  const WindSetting& wind, std::span<const GripPatch> patches) {
    const std::lock_guard lock(mutex_);
    if (car >= cars_.size()) {
        throw Error("there is no car " + std::to_string(car));
    }
    try {
        cars_[car]->set_wind(wind);
        cars_[car]->reset(pose, drawn, course, patches);
    } catch (const SimulationFault&) {
        // The car is placed and MuJoCo keeps its warning, so the next step reports it
        // with the other cars' faults.
    } catch (const Error& error) {
        throw Error("car " + std::to_string(car) + ": " + error.what());
    }
    cars_[car]->set_air_kg(air_kg);
}

void Batch::step(std::span<const float> commands, std::span<const bool> active,
                 std::span<float> rows, std::span<RunSample> samples) {
    const std::vector<CarFault> faults = step_isolating_faults(commands, active, rows, samples);
    if (!faults.empty()) {
        throw Error(faults.front().message);
    }
}

std::vector<CarFault> Batch::step_isolating_faults(std::span<const float> commands,
                                                   std::span<const bool> active,
                                                   std::span<float> rows,
                                                   std::span<RunSample> samples) {
    const std::lock_guard lock(mutex_);
    if (commands.size() != cars() * kCommandLength || active.size() != cars() ||
        rows.size() != cars() * kRowLength) {
        throw Error("a batch step needs one command, one flag and one row per car");
    }
    if (!samples.empty() && samples.size() != cars()) {
        throw Error("a batch step needs one sample per car, or none");
    }
    job_ = {commands, active, rows, samples};
    next_car_ = 0;
    for (ThreadReport& report : reports_) {
        report.failure = {};
        report.faults.clear();
    }
    pool_.run(&Batch::step_block, this);
    const Failure* first = nullptr;
    std::vector<CarFault> faults;
    for (const ThreadReport& report : reports_) {
        const Failure& failure = report.failure;
        if (failure.error && (first == nullptr || failure.car < first->car)) {
            first = &failure;
        }
        faults.insert(faults.end(), report.faults.begin(), report.faults.end());
    }
    if (first != nullptr) {
        std::rethrow_exception(first->error);
    }
    std::sort(faults.begin(), faults.end(),
              [](const CarFault& one, const CarFault& other) { return one.car < other.car; });
    return faults;
}

// Threads take the next few cars until none are left, so a slow core holds nobody up.
void Batch::step_block(void* batch, std::size_t block) noexcept {
    Batch& self = *static_cast<Batch*>(batch);
    ThreadReport& report = self.reports_[block];
    Failure& failure = report.failure;
    while (true) {
        const std::size_t begin = self.next_car_.fetch_add(self.chunk_);
        if (begin >= self.cars()) {
            return;
        }
        const std::size_t end = std::min(begin + self.chunk_, self.cars());
        for (std::size_t car = begin; car < end; ++car) {
            try {
                self.step_car(car);
            } catch (const SimulationFault& fault) {
                std::fill_n(self.job_.rows.data() + car * kRowLength, kRowLength, 0.0F);
                report.faults.push_back({car, fault.warning(), fault.time_s(),
                                         "car " + std::to_string(car) + ": " + fault.what()});
            } catch (const std::exception& error) {
                // This thread's cars only go up, so its first failure is its lowest.
                if (!failure.error) {
                    failure = {car, std::make_exception_ptr(Error(
                                        "car " + std::to_string(car) + ": " + error.what()))};
                }
            }
        }
    }
}

void Batch::step_car(std::size_t car) {
    float* row = job_.rows.data() + car * kRowLength;
    if (!job_.active[car]) {
        std::fill_n(row, kRowLength, 0.0F);
        return;
    }
    const float* command = job_.commands.data() + car * kCommandLength;
    Controls controls;
    std::copy_n(command, kNozzleCount, controls.throttles.begin());
    const float* next = command + kNozzleCount;
    controls.pedal = static_cast<double>(*next++);
    controls.steer = static_cast<double>(*next++);
    const Vec3 impulse_n_s = {next[0], next[1], next[2]};
    const Vec3 angular_n_m_s = {next[3], next[4], next[5]};
    Simulator& sim = *cars_[car];
    // Before the pose below, so the step's impact speeds include the push. Skipped when
    // there is none: even a push of nothing rounds the velocity.
    if (impulse_n_s != Vec3{} || angular_n_m_s != Vec3{}) {
        sim.push(impulse_n_s, angular_n_m_s);
    }
    const Pose before = sim.pose();
    sim.step(controls);
    write_row(sim, before, row);
    if (!job_.samples.empty()) {
        RunSample& sample = job_.samples[car];
        sim.sample(sample);
        sample.valve_command = controls.throttles;
    }
}

}  // namespace ninelives

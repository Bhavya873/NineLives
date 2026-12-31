#include "ninelives/recorder.hpp"

#include <algorithm>
#include <cerrno>
#include <condition_variable>
#include <cstdio>
#include <mutex>
#include <set>
#include <system_error>
#include <thread>

#define MCAP_IMPLEMENTATION
#include <google/protobuf/descriptor.pb.h>
#include <mcap/writer.hpp>

#include "foxglove/FrameTransform.pb.h"
#include "ninelives/error.hpp"
#include "ninelives/recording/v1/recording.pb.h"

namespace ninelives {
namespace {

namespace proto = ::ninelives::recording::v1;

constexpr std::uint64_t kChunkBytes = 64 * 1024;
constexpr std::string_view kSuffix = ".mcap";
constexpr std::string_view kPartialSuffix = ".mcap.partial";

// The end of step `step`, in ns of simulated time; no clock is read.
std::uint64_t step_time_ns(std::uint64_t step) {
    return step * 1'000'000'000ULL / static_cast<std::uint64_t>(kPhysicsHz);
}

// Holds a file's bytes and appends them a chunk at a time, so that a thousand runs do not
// keep a thousand files open. It keeps the first failure and drops what follows it.
class FileSink final : public mcap::IWritable {
public:
    explicit FileSink(std::filesystem::path path) : path_(std::move(path)) {}

    void end() override { append(); }
    std::uint64_t size() const override { return size_; }
    const std::filesystem::path& path() const { return path_; }
    const std::string& failure() const { return failure_; }

private:
    void handleWrite(const std::byte* data, std::uint64_t size) override {
        buffer_.insert(buffer_.end(), data, data + size);
        size_ += size;
        if (buffer_.size() >= kChunkBytes) {
            append();
        }
    }

    void append() {
        if (!failure_.empty() || buffer_.empty()) {
            buffer_.clear();
            return;
        }
        std::FILE* file = std::fopen(path_.c_str(), "ab");
        if (file == nullptr) {
            fail(errno);
            return;
        }
        const bool written =
            std::fwrite(buffer_.data(), 1, buffer_.size(), file) == buffer_.size();
        const int write_error = errno;
        // Closing writes what the C library still holds, so it can fail too.
        if (std::fclose(file) != 0 && written) {
            fail(errno);
        } else if (!written) {
            fail(write_error);
        }
        buffer_.clear();
    }

    void fail(int error) {
        failure_ = "cannot write " + path_.string() + ": " +
                   std::error_code(error, std::generic_category()).message();
        buffer_.clear();
    }

    std::filesystem::path path_;
    std::vector<std::byte> buffer_;
    std::uint64_t size_ = 0;
    std::string failure_;
};

void add_files(const google::protobuf::FileDescriptor& file, std::set<std::string>& added,
               google::protobuf::FileDescriptorSet& set) {
    if (!added.insert(std::string(file.name())).second) {
        return;
    }
    for (int i = 0; i < file.dependency_count(); ++i) {
        add_files(*file.dependency(i), added, set);
    }
    file.CopyTo(set.add_file());
}

// A message's schema as MCAP stores it: its file and every file that one imports.
mcap::Schema schema_of(const google::protobuf::Descriptor& message) {
    std::set<std::string> added;
    google::protobuf::FileDescriptorSet set;
    add_files(*message.file(), added, set);
    return {std::string(message.full_name()), "protobuf", set.SerializeAsString()};
}

template <typename Message>
void set_vector(Message& out, const Vec3& v) {
    out.set_x(v[0]);
    out.set_y(v[1]);
    out.set_z(v[2]);
}

void set_quaternion(foxglove::Quaternion& out, const Quat& q) {
    out.set_x(q[0]);
    out.set_y(q[1]);
    out.set_z(q[2]);
    out.set_w(q[3]);
}

// The messages written each step, reused so that writing one allocates little.
struct Messages {
    foxglove::FrameTransform transform;
    proto::Velocity velocity;
    proto::Thrusters thrusters;
    proto::Tank tank;
    proto::Wheels wheels;
    proto::Contacts contacts;
    proto::Sensors sensors;
    proto::Controller controller;
    proto::Event event;
    std::string bytes;
};

void fill_motion(const RunSample& sample, std::uint64_t time_ns, Messages& out) {
    auto& stamp = *out.transform.mutable_timestamp();
    stamp.set_seconds(static_cast<std::int64_t>(time_ns / 1'000'000'000ULL));
    stamp.set_nanos(static_cast<std::int32_t>(time_ns % 1'000'000'000ULL));
    out.transform.set_parent_frame_id("world");
    out.transform.set_child_frame_id("car");
    set_vector(*out.transform.mutable_translation(), sample.position_m);
    set_quaternion(*out.transform.mutable_rotation(), sample.rotation_xyzw);
    set_vector(*out.velocity.mutable_linear_m_s(), sample.linear_velocity_m_s);
    set_vector(*out.velocity.mutable_angular_rad_s(), sample.angular_velocity_rad_s);
}

void fill_wheels(const RunSample& sample, proto::Wheels& out) {
    out.Clear();
    for (std::size_t i = 0; i < kWheelCount; ++i) {
        proto::Wheel& wheel = *out.add_wheels();
        wheel.set_contact(sample.wheel_contact[i]);
        wheel.set_suspension_m(sample.suspension_m[i]);
        wheel.set_suspension_m_s(sample.suspension_m_s[i]);
        wheel.set_spin_rad_s(sample.wheel_spin_rad_s[i]);
    }
    out.set_steering_angle_rad(sample.steering_angle_rad);
}

void fill_contacts(const RunSample& sample, proto::Contacts& out) {
    out.Clear();
    for (std::size_t i = 0; i < sample.contact_count; ++i) {
        const GroundContact& contact = sample.contacts[i];
        proto::Contact& entry = *out.add_contacts();
        entry.set_part(static_cast<proto::CarPart>(contact.part));
        set_vector(*entry.mutable_position_m(), contact.position_m);
        set_vector(*entry.mutable_force_n(), contact.force_n);
        entry.set_distance_m(contact.distance_m);
    }
}

// The values of the control field called `name`.
std::span<const float> control_field(std::span<const float> control, std::string_view name) {
    std::size_t start = 0;
    for (const auto& [field, width] : kControlFields) {
        if (field == name) {
            return control.subspan(start, width);
        }
        start += width;
    }
    throw Error("no control field " + std::string(name));
}

void fill_controller(std::span<const float> control, proto::Controller& out) {
    const auto flag = [&](std::string_view name) {
        return control_field(control, name)[0] != 0.0F;
    };
    out.Clear();
    out.set_ai_in_control(flag("ai_in_control"));
    out.set_policy_out_of_envelope(flag("policy_out_of_envelope"));
    out.set_has_allocation(flag("has_allocation"));
    if (!out.has_allocation()) {
        return;
    }
    const auto requested = control_field(control, "requested_wrench");
    out.mutable_requested_wrench()->Assign(requested.begin(), requested.end());
    const auto predicted = control_field(control, "predicted_wrench");
    out.mutable_predicted_wrench()->Assign(predicted.begin(), predicted.end());
    for (const float saturated : control_field(control, "saturated")) {
        out.add_saturated(saturated != 0.0F);
    }
    out.set_iterations(static_cast<std::uint32_t>(control_field(control, "iterations")[0]));
    out.set_thrusters_locked(flag("thrusters_locked"));
}

void fill_parts(const RunSample& sample, std::span<const float> control, Messages& out) {
    const auto commanded = control_field(control, "commanded_throttles");
    out.thrusters.mutable_commanded()->Assign(commanded.begin(), commanded.end());
    out.thrusters.mutable_valve_command()->Assign(sample.valve_command.begin(),
                                                  sample.valve_command.end());
    out.thrusters.mutable_valve_opening()->Assign(sample.valve_opening.begin(),
                                                  sample.valve_opening.end());
    out.thrusters.mutable_thrust_n()->Assign(sample.thrust_n.begin(), sample.thrust_n.end());
    out.tank.set_air_kg(sample.air_kg);
    out.tank.set_air_used_kg(sample.air_used_kg);
    out.tank.set_idle_s(sample.tank_idle_s);
    out.tank.set_thrust_gate(sample.thrust_gate);
    fill_wheels(sample, out.wheels);
    fill_contacts(sample, out.contacts);
    set_vector(*out.sensors.mutable_accelerometer_m_s2(), sample.accelerometer_m_s2);
    set_vector(*out.sensors.mutable_gyro_rad_s(), sample.gyro_rad_s);
    set_quaternion(*out.sensors.mutable_orientation(), sample.orientation_xyzw);
    fill_controller(control, out.controller);
}

enum Topic : std::size_t {
    kTransform,
    kVelocity,
    kThrusters,
    kTank,
    kWheelsTopic,
    kContactsTopic,
    kSensorsTopic,
    kControllerTopic,
    kEvents,
    kObstacles,
    kCourse,
    kTopicCount
};

struct TopicSchema {
    const char* topic;
    mcap::Schema schema;
};

// In the order of `Topic`.
const std::array<TopicSchema, kTopicCount>& topics() {
    static const std::array<TopicSchema, kTopicCount> all{{
        {"/tf", schema_of(*foxglove::FrameTransform::descriptor())},
        {"/car/velocity", schema_of(*proto::Velocity::descriptor())},
        {"/car/thrusters", schema_of(*proto::Thrusters::descriptor())},
        {"/car/tank", schema_of(*proto::Tank::descriptor())},
        {"/car/wheels", schema_of(*proto::Wheels::descriptor())},
        {"/car/contacts", schema_of(*proto::Contacts::descriptor())},
        {"/car/sensors", schema_of(*proto::Sensors::descriptor())},
        {"/car/controller", schema_of(*proto::Controller::descriptor())},
        {"/car/events", schema_of(*proto::Event::descriptor())},
        {"/world/obstacles", schema_of(*proto::Obstacles::descriptor())},
        {"/world/course", schema_of(*proto::Course::descriptor())},
    }};
    return all;
}

}  // namespace

// What the queue holds: one car's step.
struct Recorder::Record {
    std::size_t car = 0;
    RunSample sample;
    std::array<float, kControlLength> control{};
    std::size_t event_count = 0;
    std::array<std::array<char, kMaxEventBytes>, kMaxStepEvents> events{};
    std::array<std::size_t, kMaxStepEvents> event_bytes{};
};

// One run's open file. Only one thread uses it at a time.
class Recorder::Run {
public:
    Run(const RecordedRun& run, const std::filesystem::path& directory)
        : seed_(run.seed),
          sink_(directory /
                ("seed_" + std::to_string(run.seed) + std::string(kPartialSuffix))) {
        mcap::McapWriterOptions options("");
        options.library = "ninelives";
        options.chunkSize = kChunkBytes;
        options.compression = mcap::Compression::Zstd;
        options.compressionLevel = mcap::CompressionLevel::Fast;
        writer_.open(sink_, options);
        for (std::size_t i = 0; i < kTopicCount; ++i) {
            mcap::Schema schema = topics()[i].schema;
            writer_.addSchema(schema);
            mcap::Channel channel(topics()[i].topic, "protobuf", schema.id);
            writer_.addChannel(channel);
            channels_[i] = channel.id;
        }
        write_world(run);
    }

    // A writer left open would write its footer into the sink as it is destroyed.
    ~Run() { writer_.terminate(); }
    Run(const Run&) = delete;
    Run& operator=(const Run&) = delete;

    std::uint64_t seed() const { return seed_; }

    // Creates the file, so that the folder is taken and one that cannot be written fails
    // before anything flies.
    void create() {
        sink_.end();
        check();
    }

    void write(const Record& record, Messages& out) {
        ++step_;
        const std::uint64_t time_ns = step_time_ns(step_);
        fill_motion(record.sample, time_ns, out);
        fill_parts(record.sample, record.control, out);
        put(kTransform, out.transform, time_ns, out.bytes);
        put(kVelocity, out.velocity, time_ns, out.bytes);
        put(kThrusters, out.thrusters, time_ns, out.bytes);
        put(kTank, out.tank, time_ns, out.bytes);
        put(kWheelsTopic, out.wheels, time_ns, out.bytes);
        put(kContactsTopic, out.contacts, time_ns, out.bytes);
        put(kSensorsTopic, out.sensors, time_ns, out.bytes);
        put(kControllerTopic, out.controller, time_ns, out.bytes);
        for (std::size_t i = 0; i < record.event_count; ++i) {
            out.event.set_json(record.events[i].data(), record.event_bytes[i]);
            put(kEvents, out.event, time_ns, out.bytes);
        }
        check();
    }

    void complete(const Metadata& metadata) {
        const mcap::Metadata record{"run", {metadata.begin(), metadata.end()}};
        check(writer_.write(record));
        writer_.close();
        check();
    }

    const std::filesystem::path& partial_path() const { return sink_.path(); }

    std::filesystem::path final_path() const {
        return sink_.path().parent_path() /
               ("seed_" + std::to_string(seed_) + std::string(kSuffix));
    }

private:
    void write_world(const RecordedRun& run) {
        proto::Obstacles out;
        for (const Obstacle& obstacle : run.obstacles) {
            proto::Obstacle& entry = *out.add_obstacles();
            entry.set_name(obstacle.name);
            entry.set_shape(static_cast<proto::Shape>(obstacle.shape));
            set_vector(*entry.mutable_position_m(), obstacle.position_m);
            set_quaternion(*entry.mutable_orientation(), obstacle.rotation_xyzw);
            set_vector(*entry.mutable_half_size_m(), obstacle.half_size_m);
            for (const Vec3& point : obstacle.points_m) {
                set_vector(*entry.add_points_m(), point);
            }
        }
        std::string bytes;
        put(kObstacles, out, 0, bytes);
        if (!run.course_json.empty()) {
            proto::Course course;
            course.set_json(run.course_json);
            put(kCourse, course, 0, bytes);
        }
    }

    void put(Topic topic, const google::protobuf::MessageLite& message, std::uint64_t time_ns,
             std::string& bytes) {
        if (!message.SerializeToString(&bytes)) {
            throw Error("cannot serialise a message for " + std::string(topics()[topic].topic));
        }
        mcap::Message out;
        out.channelId = channels_[topic];
        out.sequence = static_cast<std::uint32_t>(step_);
        out.logTime = time_ns;
        out.publishTime = time_ns;
        out.data = reinterpret_cast<const std::byte*>(bytes.data());
        out.dataSize = bytes.size();
        check(writer_.write(out));
    }

    static void check(const mcap::Status& status) {
        if (!status.ok()) {
            throw Error("MCAP: " + status.message);
        }
    }

    void check() const {
        if (!sink_.failure().empty()) {
            throw Error(sink_.failure());
        }
    }

    std::uint64_t seed_;
    FileSink sink_;
    mcap::McapWriter writer_;
    std::array<mcap::ChannelId, kTopicCount> channels_{};
    std::uint64_t step_ = 0;
};

// A queue of records and the thread that writes them. One thread fills it.
class Recorder::Writer {
public:
    Writer(std::size_t records, const std::vector<std::unique_ptr<Run>>& runs)
        : queue_(records), runs_(runs), thread_(&Writer::write_queued, this) {}
    ~Writer() { stop(); }
    Writer(const Writer&) = delete;
    Writer& operator=(const Writer&) = delete;

    // The next free record, to fill and then `publish`. Waits while the queue is full.
    Record& reserve() {
        if (reserved_ == free_) {
            publish();
            std::unique_lock lock(mutex_);
            if (size_ == queue_.size() && failure_.empty()) {
                ++waits_;
                freed_.wait(lock,
                            [this] { return size_ < queue_.size() || !failure_.empty(); });
            }
            throw_if_failed();
            free_ = queue_.size() - size_;
            // Writing moves `head_` and `size_` by the same amount, so this stays.
            tail_ = (head_ + size_) % queue_.size();
        }
        return queue_[(tail_ + reserved_++) % queue_.size()];
    }

    // Hands the reserved records to the writer thread, waking it once.
    void publish() {
        if (reserved_ == 0) {
            return;
        }
        {
            const std::lock_guard lock(mutex_);
            throw_if_failed();
            size_ += reserved_;
        }
        queued_.notify_one();
        tail_ = (tail_ + reserved_) % queue_.size();
        free_ -= reserved_;
        reserved_ = 0;
    }

    // Writes what is queued and ends the thread.
    void stop() {
        if (!thread_.joinable()) {
            return;
        }
        {
            const std::lock_guard lock(mutex_);
            closing_ = true;
        }
        queued_.notify_one();
        thread_.join();
    }

    bool stopped() const { return !thread_.joinable(); }

    // Call after `stop`.
    void require_success() const { throw_if_failed(); }

    std::uint64_t waits() const { return waits_; }

private:
    void throw_if_failed() const {
        if (!failure_.empty()) {
            throw Error("recording failed: " + failure_);
        }
    }

    void write_queued() noexcept;

    // A ring: the pushing thread fills behind `size_`, the writer empties from `head_`.
    std::vector<Record> queue_;
    const std::vector<std::unique_ptr<Run>>& runs_;
    std::size_t head_ = 0;
    std::size_t size_ = 0;
    std::mutex mutex_;
    std::condition_variable queued_;
    std::condition_variable freed_;
    std::string failure_;
    bool closing_ = false;
    // The pushing thread's own.
    std::size_t tail_ = 0;
    std::size_t free_ = 0;
    std::size_t reserved_ = 0;
    std::uint64_t waits_ = 0;
    std::thread thread_;
};

void Recorder::Writer::write_queued() noexcept {
    try {
        Messages messages;
        std::unique_lock lock(mutex_);
        while (true) {
            queued_.wait(lock, [this] { return size_ > 0 || closing_; });
            if (size_ == 0) {
                return;
            }
            // Free the records a few at a time, so a waiting push goes on early.
            const std::size_t count = std::min(size_, std::max<std::size_t>(1, queue_.size() / 8));
            const std::size_t first = head_;
            lock.unlock();
            for (std::size_t i = 0; i < count; ++i) {
                const Record& record = queue_[(first + i) % queue_.size()];
                runs_[record.car]->write(record, messages);
            }
            lock.lock();
            head_ = (head_ + count) % queue_.size();
            size_ -= count;
            freed_.notify_one();
        }
    } catch (const std::exception& error) {
        // Handed to the pushing thread, which throws it.
        {
            const std::lock_guard lock(mutex_);
            failure_ = error.what();
        }
        freed_.notify_one();
    }
}

namespace {

void require_no_recordings(const std::filesystem::path& directory) {
    for (const auto& entry : std::filesystem::directory_iterator(directory)) {
        const std::string name = entry.path().filename().string();
        if (name.ends_with(kSuffix) || name.ends_with(kPartialSuffix)) {
            throw Error(directory.string() + " already holds recordings (" + name +
                        "); choose an empty folder");
        }
    }
}

// Refuses events that a record cannot hold.
void check_events(std::span<const StepEvent> events, std::size_t cars) {
    std::size_t of_car = 0;
    for (std::size_t i = 0; i < events.size(); ++i) {
        const StepEvent& event = events[i];
        if (event.car >= cars || (i > 0 && event.car < events[i - 1].car)) {
            throw Error("events must be of cars of the batch, ordered by car");
        }
        if (event.json.size() > kMaxEventBytes) {
            throw Error("an event is longer than " + std::to_string(kMaxEventBytes) +
                        " bytes: " + event.json);
        }
        of_car = i > 0 && event.car == events[i - 1].car ? of_car + 1 : 1;
        if (of_car > kMaxStepEvents) {
            throw Error("car " + std::to_string(event.car) + " had more than " +
                        std::to_string(kMaxStepEvents) + " events in one step");
        }
    }
}

}  // namespace

Recorder::Recorder(Options options) : samples_(options.cars), runs_(options.cars) {
    if (options.queue_records == 0) {
        throw Error("a recording needs a queue of at least one record");
    }
    std::error_code error;
    std::filesystem::create_directories(options.directory, error);
    if (error) {
        throw Error("cannot create " + options.directory.string() + ": " + error.message());
    }
    require_no_recordings(options.directory);
    std::set<std::uint64_t> seeds;
    try {
        for (const RecordedRun& run : options.runs) {
            const std::size_t car = run.car;
            if (car >= runs_.size() || runs_[car] || !seeds.insert(run.seed).second) {
                throw Error(
                    "a recording needs each car and seed once, and only cars of the batch");
            }
            runs_[car] = std::make_unique<Run>(run, options.directory);
            runs_[car]->create();
        }
        writer_ = std::make_unique<Writer>(options.queue_records, runs_);
    } catch (...) {
        std::error_code ignored;
        for (const auto& run : runs_) {
            if (run) {
                std::filesystem::remove(run->partial_path(), ignored);
            }
        }
        throw;
    }
}

Recorder::~Recorder() {
    // The writer thread uses the runs, so it ends before their files are touched.
    writer_->stop();
    if (finished_) {
        return;
    }
    for (const auto& run : runs_) {
        if (!run) {
            continue;
        }
        std::error_code error;
        std::filesystem::remove(run->partial_path(), error);
        if (error) {
            std::fprintf(stderr, "could not delete %s: %s\n", run->partial_path().c_str(),
                         error.message().c_str());
        }
    }
}

void Recorder::push(std::span<const bool> active, std::span<const float> control,
                    std::span<const StepEvent> events) {
    const std::size_t cars = runs_.size();
    if (active.size() != cars || control.size() != cars * kControlLength) {
        throw Error("a recorded step needs one flag and one control row per car");
    }
    // Also after a `finish` that failed: nothing would empty the queue.
    if (writer_->stopped()) {
        throw Error("the recording has already finished");
    }
    check_events(events, cars);
    auto next = events.begin();
    for (std::size_t car = 0; car < cars; ++car) {
        const auto first = next;
        while (next != events.end() && next->car == car) {
            ++next;
        }
        if (!active[car] || !runs_[car]) {
            continue;
        }
        Record& record = writer_->reserve();
        record.car = car;
        record.sample = samples_[car];
        std::copy_n(control.begin() + static_cast<std::ptrdiff_t>(car * kControlLength),
                    kControlLength, record.control.begin());
        record.event_count = 0;
        for (auto event = first; event != next; ++event) {
            std::copy(event->json.begin(), event->json.end(),
                      record.events[record.event_count].begin());
            record.event_bytes[record.event_count] = event->json.size();
            ++record.event_count;
        }
    }
    writer_->publish();
}

void Recorder::finish(const std::map<std::uint64_t, Metadata>& keep) {
    if (writer_->stopped()) {
        throw Error("the recording has already finished");
    }
    writer_->stop();
    writer_->require_success();
    std::vector<const Run*> kept;
    try {
        for (const auto& run : runs_) {
            const auto found = run ? keep.find(run->seed()) : keep.end();
            if (found != keep.end()) {
                run->complete(found->second);
                kept.push_back(run.get());
            }
        }
        if (kept.size() != keep.size()) {
            throw Error("asked to keep a seed that was not recorded");
        }
        // Only now does any file get its final name.
        for (const Run* run : kept) {
            std::filesystem::rename(run->partial_path(), run->final_path());
        }
        for (const auto& run : runs_) {
            if (run && !keep.contains(run->seed())) {
                std::filesystem::remove(run->partial_path());
            }
        }
    } catch (const std::exception& error) {
        throw Error(std::string("recording failed: ") + error.what());
    }
    finished_ = true;
}

std::uint64_t Recorder::waits() const { return writer_->waits(); }

}  // namespace ninelives

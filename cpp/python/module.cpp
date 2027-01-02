// The `ninelives_mujoco` Python module: a thin wrapper around ninelives::Simulator.
#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <pybind11/stl/filesystem.h>

#include <initializer_list>
#include <optional>
#include <string>
#include <tuple>
#include <vector>

#include "ninelives/batch.hpp"
#include "ninelives/error.hpp"
#include "ninelives/recorder.hpp"
#include "ninelives/simulator.hpp"

namespace py = pybind11;
using namespace pybind11::literals;

namespace {

// A C-contiguous array of exactly this type: nothing is converted or copied.
template <typename T>
using Table = py::array_t<T, py::array::c_style>;

void require_shape(const py::array& array, std::initializer_list<py::ssize_t> shape,
                   const char* name) {
    bool fits = array.ndim() == static_cast<py::ssize_t>(shape.size());
    py::ssize_t axis = 0;
    for (const py::ssize_t size : shape) {
        fits = fits && array.shape(axis++) == size;
    }
    if (!fits) {
        std::string wanted;
        for (const py::ssize_t size : shape) {
            wanted += (wanted.empty() ? "" : ", ") + std::to_string(size);
        }
        throw ninelives::Error(std::string(name) + " must have shape (" + wanted + ")");
    }
}

// Placements are cars x 15: position, rotation (x, y, z, w), linear and angular velocity
// in the world frame, air in kg, wheel spin in rad/s (crates/nl-py/src/mujoco_episodes.rs).
constexpr py::ssize_t kPlacementLength = 15;

// A car's wind: mean speed, gust size, gust time constant, direction
// (crates/nl-py/src/mujoco_episodes.rs). Its seed comes in an array of its own.
constexpr py::ssize_t kWindLength = 4;

// One car's course: the car, its boxes (centre, half size, rotation x, y, z, w), the
// corners of each convex hull and its slippery patches (start, yaw in rad, length, width,
// grip).
using CarCourse = std::tuple<std::size_t, std::vector<std::array<double, 10>>,
                             std::vector<std::vector<ninelives::Vec3>>,
                             std::vector<std::array<double, 7>>>;

// What one car's course puts in its world.
struct Ground {
    std::vector<ninelives::Solid> solids;
    std::vector<ninelives::GripPatch> patches;
};

// Each car's ground, from the courses of those marked in `mask`.
std::vector<Ground> read_courses(const std::vector<CarCourse>& courses,
                                 const Table<bool>& mask) {
    std::vector<Ground> grounds(static_cast<std::size_t>(mask.size()));
    for (const auto& [car, boxes, hulls, patches] : courses) {
        if (car >= grounds.size() || !mask.data()[car]) {
            throw ninelives::Error("a course is given for car " + std::to_string(car) +
                                   ", which is not being placed");
        }
        for (const std::array<double, 10>& box : boxes) {
            grounds[car].solids.emplace_back(ninelives::Box{{box[0], box[1], box[2]},
                                                            {box[3], box[4], box[5]},
                                                            {box[6], box[7], box[8], box[9]}});
        }
        for (const std::vector<ninelives::Vec3>& points : hulls) {
            grounds[car].solids.emplace_back(ninelives::Hull{points});
        }
        for (const std::array<double, 7>& patch : patches) {
            grounds[car].patches.push_back(
                {{patch[0], patch[1], patch[2]}, patch[3], patch[4], patch[5], patch[6]});
        }
    }
    return grounds;
}

// A car's row laid out as `kCarFields`.
ninelives::DrawnCar read_car(const float* next) {
    const auto take = [&next](auto& values) {
        for (float& value : values) {
            value = *next++;
        }
    };
    ninelives::DrawnCar car{};
    car.mass_kg = *next++;
    take(car.center_of_mass_m);
    take(car.inertia_kg_m2);
    take(car.max_force_n);
    car.valve_time_constant_s = *next++;
    car.friction_slip = *next++;
    car.ground_friction = *next++;
    car.thrust_scale = *next++;
    car.unlimited_air = *next++ != 0.0F;
    car.tank_capacity_kg = *next++;
    return car;
}

void require_car(const ninelives::Batch& batch, std::size_t index) {
    if (index >= batch.cars()) {
        throw ninelives::Error("there is no car " + std::to_string(index));
    }
}

py::dict car_dict(const ninelives::Batch& batch, std::size_t index) {
    require_car(batch, index);
    const ninelives::DrawnCar car = batch.car(index).current_car();
    return py::dict(
        "mass_kg"_a = car.mass_kg, "center_of_mass_m"_a = car.center_of_mass_m,
        "inertia_kg_m2"_a = car.inertia_kg_m2, "max_force_n"_a = car.max_force_n,
        "valve_time_constant_s"_a = car.valve_time_constant_s,
        "friction_slip"_a = car.friction_slip, "ground_friction"_a = car.ground_friction,
        "thrust_scale"_a = car.thrust_scale, "unlimited_air"_a = car.unlimited_air,
        "tank_capacity_kg"_a = car.tank_capacity_kg);
}

void place_cars(ninelives::Batch& batch, const Table<bool>& mask,
                const Table<float>& placements, const std::optional<Table<bool>>& drawn,
                const std::optional<Table<float>>& drawn_cars,
                const std::vector<CarCourse>& courses,
                const std::optional<Table<float>>& winds,
                const std::optional<Table<std::uint64_t>>& wind_seeds) {
    const auto cars = static_cast<py::ssize_t>(batch.cars());
    constexpr auto kCarWidth = static_cast<py::ssize_t>(ninelives::kCarLength);
    require_shape(mask, {cars}, "mask");
    require_shape(placements, {cars, kPlacementLength}, "placements");
    if (drawn.has_value() != drawn_cars.has_value()) {
        throw ninelives::Error("give both drawn and cars, or neither");
    }
    if (drawn) {
        require_shape(*drawn, {cars}, "drawn");
        require_shape(*drawn_cars, {cars, kCarWidth}, "cars");
    }
    if (winds.has_value() != wind_seeds.has_value()) {
        throw ninelives::Error("give both winds and wind_seeds, or neither");
    }
    if (winds) {
        require_shape(*winds, {cars, kWindLength}, "winds");
        require_shape(*wind_seeds, {cars}, "wind_seeds");
    }
    const std::vector<Ground> grounds = read_courses(courses, mask);
    for (py::ssize_t car = 0; car < cars; ++car) {
        if (!mask.data()[car]) {
            continue;
        }
        const float* v = placements.data() + car * kPlacementLength;
        const ninelives::Pose pose{{v[0], v[1], v[2]},
                                   {v[3], v[4], v[5], v[6]},
                                   {v[7], v[8], v[9]},
                                   {v[10], v[11], v[12]},
                                   v[14]};
        std::optional<ninelives::DrawnCar> drawn_car;
        if (drawn && drawn->data()[car]) {
            drawn_car = read_car(drawn_cars->data() + car * kCarWidth);
        }
        ninelives::WindSetting wind;
        if (winds) {
            const float* w = winds->data() + car * kWindLength;
            wind = {{w[0], w[1], w[2]}, w[3], wind_seeds->data()[car]};
        }
        const auto index = static_cast<std::size_t>(car);
        batch.place(index, pose, v[13], drawn_car, grounds[index].solids, wind,
                    grounds[index].patches);
    }
}

// The arrays of one step, as the batch takes them.
struct StepSpans {
    std::span<const float> commands;
    std::span<const bool> active;
    std::span<float> rows;
    std::span<ninelives::RunSample> samples;
};

StepSpans step_spans(ninelives::Batch& batch, const Table<float>& commands,
                     const Table<bool>& active, Table<float>& rows,
                     ninelives::Recorder* recorder) {
    const auto cars = static_cast<py::ssize_t>(batch.cars());
    require_shape(commands, {cars, ninelives::kCommandLength}, "commands");
    require_shape(active, {cars}, "active");
    require_shape(rows, {cars, ninelives::kRowLength}, "rows");
    const std::span<const float> values(commands.data(),
                                        static_cast<std::size_t>(commands.size()));
    const std::span<const bool> flags(active.data(), static_cast<std::size_t>(active.size()));
    // Refuses a read-only array.
    const std::span<float> output(rows.mutable_data(), static_cast<std::size_t>(rows.size()));
    const std::span<ninelives::RunSample> samples =
        recorder == nullptr ? std::span<ninelives::RunSample>{} : recorder->samples();
    return {values, flags, output, samples};
}

void step_batch(ninelives::Batch& batch, const Table<float>& commands,
                const Table<bool>& active, Table<float>& rows,
                ninelives::Recorder* recorder) {
    const StepSpans step = step_spans(batch, commands, active, rows, recorder);
    const py::gil_scoped_release release;
    batch.step(step.commands, step.active, step.rows, step.samples);
}

std::vector<ninelives::CarFault> step_batch_isolating_faults(
    ninelives::Batch& batch, const Table<float>& commands, const Table<bool>& active,
    Table<float>& rows, ninelives::Recorder* recorder) {
    const StepSpans step = step_spans(batch, commands, active, rows, recorder);
    const py::gil_scoped_release release;
    return batch.step_isolating_faults(step.commands, step.active, step.rows, step.samples);
}

void add_batch(py::module_& module) {
    using ninelives::Batch;
    module.attr("ROW_FIELDS") = ninelives::kRowFields;
    module.attr("CAR_FIELDS") = ninelives::kCarFields;
    module.attr("COMMAND_FIELDS") = ninelives::kCommandFields;
    py::class_<ninelives::CarFault>(module, "CarFault")
        .def_readonly("car", &ninelives::CarFault::car)
        .def_readonly("warning", &ninelives::CarFault::warning)
        .def_readonly("time_s", &ninelives::CarFault::time_s)
        .def_readonly("message", &ninelives::CarFault::message);
    py::class_<Batch>(module, "Batch")
        .def(py::init([](const std::string& urdf, const std::string& vehicle_toml,
                         const std::string& modes_toml, const std::string& scenarios_toml,
                         const std::string& mode, std::size_t cars, std::size_t threads,
                         int mujoco_steps_per_tick) {
                 ninelives::SimulatorSetup setup{urdf, vehicle_toml, modes_toml,
                                                 scenarios_toml, mode};
                 setup.mujoco_steps_per_tick = mujoco_steps_per_tick;
                 return std::make_unique<Batch>(setup, cars, threads);
             }),
             py::kw_only(), "urdf"_a, "vehicle_toml"_a, "modes_toml"_a, "scenarios_toml"_a,
             "mode"_a, "cars"_a, "threads"_a, "mujoco_steps_per_tick"_a = 1)
        .def_property_readonly("cars", &Batch::cars)
        .def_property_readonly("threads", &Batch::threads)
        .def("place", &place_cars, "mask"_a.noconvert(), "placements"_a.noconvert(),
             "drawn"_a.noconvert() = py::none(), "cars"_a.noconvert() = py::none(),
             "courses"_a = std::vector<CarCourse>{}, "winds"_a.noconvert() = py::none(),
             "wind_seeds"_a.noconvert() = py::none(),
             "Resets the marked cars at their placements, those marked in `drawn` as their "
             "row of `cars`, the others as the configs' car. `courses` lists the solids and "
             "slippery patches of the cars that have any. `winds` and `wind_seeds` are each "
             "car's wind; without them the air is calm.")
        .def(
            "scene_xml",
            [](const Batch& self, std::size_t index) {
                require_car(self, index);
                return self.car(index).scene_xml();
            },
            "index"_a, "One car's world as MJCF text.")
        .def("car", &car_dict, "index"_a, "One car as its MuJoCo model holds it now.")
        .def("step", &step_batch, "commands"_a.noconvert(), "active"_a.noconvert(),
             "rows"_a.noconvert(), "recorder"_a = nullptr,
             "One physics step of the active cars, written into rows (and sampled for "
             "`recorder`); releases the GIL.")
        .def("step_isolating_faults", &step_batch_isolating_faults, "commands"_a.noconvert(),
             "active"_a.noconvert(), "rows"_a.noconvert(), "recorder"_a = nullptr,
             "`step`, except that a car MuJoCo broke raises nothing: its row is zero and it "
             "is returned as a CarFault, until it is placed again.");
}

void push_step(ninelives::Recorder& recorder, const Table<bool>& active,
               const Table<float>& control,
               const std::vector<std::pair<std::size_t, std::string>>& events) {
    const auto cars = static_cast<py::ssize_t>(recorder.samples().size());
    require_shape(active, {cars}, "active");
    require_shape(control, {cars, ninelives::kControlLength}, "control");
    std::vector<ninelives::StepEvent> step_events;
    step_events.reserve(events.size());
    for (const auto& [car, json] : events) {
        step_events.push_back({car, json});
    }
    const std::span<const bool> flags(active.data(), static_cast<std::size_t>(active.size()));
    const std::span<const float> states(control.data(),
                                        static_cast<std::size_t>(control.size()));
    const py::gil_scoped_release release;
    recorder.push(flags, states, step_events);
}

void add_run_sample(py::module_& module) {
    using ninelives::GroundContact;
    using ninelives::RunSample;
    py::class_<GroundContact>(module, "GroundContact")
        .def_property_readonly(
            "part", [](const GroundContact& self) { return static_cast<int>(self.part); })
        .def_readonly("position_m", &GroundContact::position_m)
        .def_readonly("force_n", &GroundContact::force_n)
        .def_readonly("distance_m", &GroundContact::distance_m);
    py::class_<RunSample>(module, "RunSample")
        .def_readonly("thrust_n", &RunSample::thrust_n)
        .def_readonly("thrust_gate", &RunSample::thrust_gate)
        .def_readonly("wheel_spin_rad_s", &RunSample::wheel_spin_rad_s)
        .def_property_readonly("contacts", [](const RunSample& self) {
            return std::vector<GroundContact>(
                self.contacts.begin(),
                self.contacts.begin() + static_cast<std::ptrdiff_t>(self.contact_count));
        });
}

std::unique_ptr<ninelives::Recorder> make_recorder(
    const ninelives::Batch& batch, const std::filesystem::path& directory,
    const std::vector<std::tuple<std::size_t, std::uint64_t, std::string>>& runs) {
    std::vector<ninelives::RecordedRun> recorded;
    recorded.reserve(runs.size());
    for (const auto& [car, seed, course_json] : runs) {
        require_car(batch, car);
        recorded.push_back({car, seed, batch.car(car).obstacles(), course_json});
    }
    return std::make_unique<ninelives::Recorder>(
        ninelives::Recorder::Options{directory, batch.cars(), std::move(recorded)});
}

void add_recorder(py::module_& module) {
    using ninelives::Recorder;
    module.attr("CONTROL_FIELDS") = ninelives::kControlFields;
    py::class_<Recorder>(module, "Recorder")
        .def(py::init(&make_recorder), "batch"_a, "directory"_a, "runs"_a,
             "Records the (car, seed, course JSON) runs into `directory`, each with the "
             "obstacles of its car's world now; a run without a course has empty JSON.")
        .def("push", &push_step, "active"_a.noconvert(), "control"_a.noconvert(), "events"_a,
             "Queues the step the batch just took; releases the GIL while it waits.")
        .def("finish", &Recorder::finish, "keep"_a, py::call_guard<py::gil_scoped_release>(),
             "Completes the files of the seeds in `keep` with their metadata and deletes "
             "the rest.")
        .def_property_readonly("waits", &Recorder::waits);
}

}  // namespace

PYBIND11_MODULE(ninelives_mujoco, module) {
    using namespace ninelives;
    module.doc() = "The Nine Lives car in MuJoCo (docs/adr/004). Repo axes: +Y up.";
    py::register_exception<Error>(module, "SimulationError", PyExc_ValueError);
    module.attr("PHYSICS_DT_S") = kPhysicsDtS;

    add_batch(module);
    add_recorder(module);
    add_run_sample(module);

    py::class_<CarState>(module, "CarState")
        .def_readonly("gravity_dir_body", &CarState::gravity_dir_body)
        .def_readonly("angular_velocity_body_rad_s", &CarState::angular_velocity_body_rad_s)
        .def_readonly("linear_velocity_body_m_s", &CarState::linear_velocity_body_m_s)
        .def_readonly("height_m", &CarState::height_m)
        .def_readonly("wheel_contact", &CarState::wheel_contact)
        .def_readonly("mode_thrust_scale", &CarState::mode_thrust_scale)
        .def_readonly("tank_gate", &CarState::tank_gate);

    py::class_<Pose>(module, "Pose")
        .def_readonly("position_m", &Pose::position_m)
        .def_readonly("rotation_xyzw", &Pose::rotation_xyzw)
        .def_readonly("linear_velocity_m_s", &Pose::linear_velocity_m_s)
        .def_readonly("angular_velocity_rad_s", &Pose::angular_velocity_rad_s);

    py::class_<Sensors>(module, "Sensors")
        .def_readonly("accelerometer_m_s2", &Sensors::accelerometer_m_s2)
        .def_readonly("gyro_rad_s", &Sensors::gyro_rad_s)
        .def_readonly("orientation_xyzw", &Sensors::orientation_xyzw)
        .def_readonly("wheel_contact", &Sensors::wheel_contact)
        .def_readonly("suspension_m", &Sensors::suspension_m)
        .def_readonly("suspension_m_s", &Sensors::suspension_m_s);

    py::class_<Simulator>(module, "Simulator")
        .def(py::init([](const std::string& urdf, const std::string& vehicle_toml,
                         const std::string& modes_toml, const std::string& scenarios_toml,
                         const std::string& mode, const std::string& wind, std::uint64_t seed) {
                 return std::make_unique<Simulator>(SimulatorSetup{
                     urdf, vehicle_toml, modes_toml, scenarios_toml, mode, wind, seed});
             }),
             py::kw_only(), "urdf"_a, "vehicle_toml"_a, "modes_toml"_a, "scenarios_toml"_a,
             "mode"_a = "realistic", "wind"_a = "off", "seed"_a = 0)
        .def("reset", py::overload_cast<>(&Simulator::reset))
        .def(
            "place",
            [](Simulator& self, const Vec3& position_m, const Quat& rotation_xyzw,
               const Vec3& linear_velocity_m_s, const Vec3& angular_velocity_rad_s) {
                self.reset(Pose{position_m, rotation_xyzw, linear_velocity_m_s,
                                angular_velocity_rad_s});
            },
            "position_m"_a, "rotation_xyzw"_a = Quat{0.0, 0.0, 0.0, 1.0},
            "linear_velocity_m_s"_a = Vec3{}, "angular_velocity_rad_s"_a = Vec3{},
            "Resets the car at this pose, with valves shut and a full tank.")
        .def(
            "step",
            [](Simulator& self, const Throttles& throttles, double pedal, double steer) {
                self.step({throttles, pedal, steer});
            },
            "throttles"_a = Throttles{}, "pedal"_a = 0.0, "steer"_a = 0.0)
        .def("pose", &Simulator::pose)
        .def("car_state", &Simulator::car_state)
        .def("sensors", &Simulator::sensors)
        .def(
            "sample",
            [](const Simulator& self) {
                RunSample out;
                self.sample(out);
                return out;
            },
            "What a recording keeps of the car; the valve command is left zero.")
        .def("qpos", &Simulator::qpos)
        .def("scene_xml", &Simulator::scene_xml)
        .def_property_readonly("time_s", &Simulator::time_s)
        .def_property_readonly("steering_angle_rad", &Simulator::steering_angle_rad)
        .def_property_readonly("valve_openings",
                               [](const Simulator& self) { return self.valves().effective(); })
        .def_property_readonly("air_kg",
                               [](const Simulator& self) { return self.tank().air_kg(); })
        .def_property_readonly("air_used_kg",
                               [](const Simulator& self) { return self.tank().air_used_kg(); });
}

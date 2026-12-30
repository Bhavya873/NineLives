// The `ninelives_mujoco` Python module: a thin wrapper around ninelives::Simulator.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "ninelives/error.hpp"
#include "ninelives/simulator.hpp"

namespace py = pybind11;
using namespace pybind11::literals;

PYBIND11_MODULE(ninelives_mujoco, module) {
    using namespace ninelives;
    module.doc() = "The Nine Lives car in MuJoCo (docs/adr/004). Repo axes: +Y up.";
    py::register_exception<Error>(module, "SimulationError", PyExc_ValueError);
    module.attr("PHYSICS_DT_S") = kPhysicsDtS;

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

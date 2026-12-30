// The compiled MuJoCo model of the car: assets/car/car.urdf plus a free joint, ground,
// thruster actuators, suspension springs, steering holds and sensors. It also records
// where each of those lives in mjModel and mjData.
#pragma once

#include <array>
#include <string>

#include "ninelives/config.hpp"
#include "ninelives/conventions.hpp"
#include "ninelives/mujoco_ptr.hpp"

namespace ninelives {

struct WheelIds {
    int body;
    int tyre_geom;
    int spin_dof;
    int suspension_qpos;
    int suspension_dof;
    int suspension_actuator;
    // Addresses in mjData.sensordata.
    int contact_sensor;
    int position_sensor;
    int velocity_sensor;
};

struct CarIds {
    int chassis_body;
    int ground_geom;
    int root_qpos;
    int root_dof;
    int accelerometer_sensor;
    int gyro_sensor;
    int orientation_sensor;
    std::array<int, kNozzleCount> thruster_actuator;
    std::array<WheelIds, kWheelCount> wheels;
    std::array<int, kSteeredWheelCount> steering_equality;
    std::array<int, kSteeredWheelCount> steering_qpos;
};

class CarModel {
public:
    // `urdf` is the text of assets/car/car.urdf, generated from the same vehicle config.
    CarModel(const std::string& urdf, const VehicleConfig& vehicle);

    // Not const: the simulator changes spring rates, brakes and steering while running.
    mjModel& mujoco() { return *model_; }
    const mjModel& mujoco() const { return *model_; }
    const CarIds& ids() const { return ids_; }
    // The whole scene as MJCF text, for renderers.
    const std::string& scene_xml() const { return scene_xml_; }

private:
    ModelPtr model_;
    CarIds ids_{};
    std::string scene_xml_;
};

}  // namespace ninelives

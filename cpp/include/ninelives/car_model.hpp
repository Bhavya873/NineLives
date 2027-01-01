// The compiled MuJoCo model of the car: assets/car/car.urdf plus a free joint, ground, any
// fixed solids of the scene and of the car's course, thruster actuators, suspension springs,
// steering holds and sensors. It also records where the car's parts live in mjModel and
// mjData.
#pragma once

#include <array>
#include <cstddef>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <vector>

#include "ninelives/config.hpp"
#include "ninelives/conventions.hpp"
#include "ninelives/frames.hpp"
#include "ninelives/mujoco_ptr.hpp"
#include "ninelives/scene.hpp"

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
    // The tank's gas, or -1 in a car whose air weighs nothing.
    int gas_body;
    int ground_geom;
    // The chassis' highest collision box.
    int roof_geom;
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

// MuJoCo's arena and stack for one car. Its default is about 15 MB, too much for hundreds
// of cars; tests/test_batch.cpp measures how little of this violent drops use. No room for
// contacts or constraints is a MuJoCo warning, which `Simulator` raises as an error; a
// stack overflow ends the process.
inline constexpr std::size_t kArenaBytes = 1U << 20U;

// One car as randomization drew it: every value that can differ from the configs' car
// (crates/nl-py/src/mujoco_episodes.rs `CAR_FIELDS`). Vectors are in the body frame.
struct DrawnCar {
    // The whole car without air.
    float mass_kg;
    std::array<float, 3> center_of_mass_m;
    // Roll, yaw, pitch, about the centre of mass.
    std::array<float, 3> inertia_kg_m2;
    // Zero for a nozzle stuck shut.
    std::array<float, kNozzleCount> max_force_n;
    float valve_time_constant_s;
    float friction_slip;
    // Of the body against the ground; the tyres use `friction_slip`.
    float ground_friction;
    float thrust_scale;
    bool unlimited_air;
    float tank_capacity_kg;
};

// The mass, centre of mass and inertia tensor about it (row major) of a car with every
// joint at zero, in MuJoCo's chassis axes from the chassis origin.
struct MassProperties {
    double mass_kg = 0.0;
    Vec3 centre_m{};
    std::array<double, 9> inertia_kg_m2{};
};

// `body` with a point of `mass_kg` fixed to it at `at_m`.
MassProperties with_point_mass(const MassProperties& body, double mass_kg, const Vec3& at_m);

class CarModel {
public:
    // `urdf` is the text of assets/car/car.urdf, generated from the same vehicle config.
    // `timestep_s` is the length of one MuJoCo step. With `gas_centre_m` (repo axes) the
    // car has a tank whose gas has weight there. Throws on a solid with no volume.
    CarModel(const std::string& urdf, const VehicleConfig& vehicle, double timestep_s,
             const Scene& scene, const std::optional<Vec3>& gas_centre_m = std::nullopt);
    // A separate copy of the model as compiled, for another car.
    CarModel(const CarModel& other);
    CarModel(CarModel&&) noexcept = default;
    CarModel& operator=(CarModel&&) noexcept = default;
    // This car as first built, with `course` fixed in its world as well; an empty one is
    // the model as first built, which is not compiled again. World geoms come before the
    // car's, so `ids()` differ from this model's. Throws on a solid with no volume.
    CarModel with_course(std::span<const Solid> course) const;

    // Not const: the simulator changes spring rates, brakes and steering while running.
    mjModel& mujoco() { return *model_; }
    const mjModel& mujoco() const { return *model_; }
    const CarIds& ids() const { return ids_; }
    // The whole scene as MJCF text, for renderers.
    std::string scene_xml() const;

    // Makes this the car as compiled again, bit for bit.
    void restore();
    // Makes this `car`: the whole car's mass, centre of mass and inertia (the wheels and
    // hubs keep theirs, so the chassis link takes the difference), the tyres' grip and the
    // friction of everything else. `scratch` is left stale. Throws, changing nothing, on a
    // value out of range or an inertia no chassis could have.
    void apply(const DrawnCar& car, mjData& scratch);
    // The whole car's without its tank's gas, as the model holds it now. `scratch` is left
    // stale.
    MassProperties mass_properties(mjData& scratch) const;
    // Works out MuJoCo's mass constants for an empty tank and for one holding `full_kg`,
    // which must be above zero, for `set_gas`. Call after anything that changes the car's
    // mass, on a car with a tank. `scratch` is left stale.
    void weigh_gas(double full_kg, mjData& scratch);
    // Puts `gas_kg`, from 0 to `weigh_gas`'s `full_kg`, in the tank. Unlike `mj_setConst`,
    // which costs as much as a step, cheap enough to call after every step.
    void set_gas(double gas_kg);

private:
    // A world as compiled, and the spec it was compiled from. Shared by every copy of the
    // model and never changed.
    struct World {
        std::shared_ptr<const mjSpec> spec;
        std::shared_ptr<const mjModel> compiled;
    };

    // The fields of mjModel that depend on the gas' mass.
    struct GasConstants {
        std::vector<mjtNum> body_subtreemass;
        std::vector<mjtNum> body_invweight0;
        std::vector<mjtNum> dof_invweight0;
        std::vector<mjtNum> dof_M0;
        mjtNum meaninertia = 0.0;
        mjtNum meanmass = 0.0;
    };

    void read_constants(double gas_kg, mjData& scratch, GasConstants& constants);
    // Compiles `spec` as a world and takes a fresh model of it.
    void build(SpecPtr spec);
    void use(World world);

    // The car's own world, without a course.
    World base_;
    World world_;
    ContactSettings contact_;
    ModelPtr model_;
    // Everything but the chassis link.
    MassProperties rest_;
    GasConstants empty_tank_;
    GasConstants full_tank_;
    double full_gas_kg_ = 0.0;
    CarIds ids_{};
};

}  // namespace ninelives

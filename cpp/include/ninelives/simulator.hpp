// One car on flat ground, with any fixed solids its setup or course adds: MuJoCo does the rigid
// bodies, this class applies the game's rules each step in the order of
// crates/nl-sim/src/world.rs `step_car`. Every vector and quaternion here is in the repo's
// axes (+X forward, +Y up, +Z right).
#pragma once

#include <array>
#include <cstdint>
#include <functional>
#include <optional>
#include <span>
#include <string>
#include <vector>

#include "ninelives/actuators.hpp"
#include "ninelives/car_model.hpp"
#include "ninelives/config.hpp"
#include "ninelives/drive.hpp"
#include "ninelives/frames.hpp"
#include "ninelives/mujoco_ptr.hpp"
#include "ninelives/pressure_air.hpp"
#include "ninelives/sample.hpp"
#include "ninelives/wind.hpp"

namespace ninelives {

// The config files' texts and which of their presets to use.
struct SimulatorSetup {
    std::string urdf;
    std::string vehicle_toml;
    std::string modes_toml;
    std::string scenarios_toml;
    std::string mode = "realistic";
    std::string wind = "off";
    // Draws the wind's direction and gusts.
    std::uint64_t seed = 0;
    // MuJoCo steps in each 1/120 s tick, at least 1. More show how far an answer depends
    // on the step size.
    int mujoco_steps_per_tick = 1;
    Scene scene{};
};

struct Controls {
    Throttles throttles{};
    // -1..1: forward, or brake then reverse.
    double pedal = 0.0;
    // -1..1: positive turns left.
    double steer = 0.0;
};

struct Pose {
    Vec3 position_m{};
    Quat rotation_xyzw{0.0, 0.0, 0.0, 1.0};
    Vec3 linear_velocity_m_s{};
    // In the world frame.
    Vec3 angular_velocity_rad_s{};
    // Of every wheel; positive drives forward.
    double wheel_spin_rad_s = 0.0;
};

// What a controller sees (crates/nl-rules/src/car_state.rs `CarState`).
struct CarState {
    Vec3 gravity_dir_body;
    Vec3 angular_velocity_body_rad_s;
    Vec3 linear_velocity_body_m_s;
    double height_m;
    std::array<bool, kWheelCount> wheel_contact;
    float mode_thrust_scale;
    float tank_gate;
};

// The sensors' readings. They describe the car just before the latest step, as the
// game's wheel rays do.
struct Sensors {
    // Body frame; reads +g upward at rest.
    Vec3 accelerometer_m_s2;
    Vec3 gyro_rad_s;
    Quat orientation_xyzw;
    std::array<bool, kWheelCount> wheel_contact;
    // Positive is compression.
    std::array<double, kWheelCount> suspension_m;
    std::array<double, kWheelCount> suspension_m_s;
};

// A point where the body or roof box touches the ground or a fixed solid.
struct BodyContact {
    Vec3 position_m{};
    // The surface's normal there, pointing from the car into it.
    Vec3 normal{};
    // As `GroundContact::distance_m`.
    double distance_m = 0.0;
    bool roof = false;
    // The point is on a fixed solid, not the ground.
    bool solid = false;
};

// Most contact points `Simulator::body_contacts` can report. 3,000 violent drops over a
// ramp and a box reached 25 (tests/test_batch.cpp prints it); flat ground stays under 16.
inline constexpr std::size_t kMaxBodyContacts = 32;

class Simulator {
public:
    // The car starts level, wheels just touching the ground, at rest, with a full tank.
    explicit Simulator(const SimulatorSetup& setup);
    // A new car like `other`, at the start: it copies the compiled model and shares nothing.
    Simulator(const Simulator& other);
    Simulator& operator=(const Simulator&) = delete;

    // Back to the start, or to `pose`, with valves shut, a full tank and the seed's gusts
    // from the beginning. A wind direction set by the caller stays.
    void reset();
    void reset(const Pose& pose);
    // `reset` as `car` from now on, or as the configs' car without one, with the solids of
    // `course` (none: flat ground) fixed in its world and `patches` on its ground. Throws,
    // keeping the car it was, on a car that cannot be built or a patch without a size or a
    // grip.
    void reset(const Pose& pose, const std::optional<DrawnCar>& car,
               std::span<const Solid> course = {}, std::span<const GripPatch> patches = {});
    // A one-off push, taken at once by the whole car as one rigid body: a change of
    // momentum at the centre of mass and of angular momentum about it (world frame).
    void push(const Vec3& impulse_n_s, const Vec3& angular_n_m_s);
    // The car as the next step moves it: its mass properties and ground friction read back
    // from the MuJoCo model, the rest from what the step uses. The tyres' grip is the car's
    // own, also while a patch gives them less.
    DrawnCar current_car() const;
    // One physics tick of 1/120 s. Throws if the simulation diverges. `after_mujoco_step`,
    // if given, sees the car after each of the tick's MuJoCo steps.
    void step(const Controls& controls, const std::function<void()>& after_mujoco_step = {});

    Pose pose() const;
    CarState car_state() const;
    Sensors sensors() const;
    // Fills `contacts` from the start and returns how many there are; the rest are zeroed.
    // Throws if there are more than fit.
    std::size_t body_contacts(std::array<BodyContact, kMaxBodyContacts>& contacts) const;
    // Everything a recording keeps of the car, except the command it was given. Throws if
    // there are more ground contacts than fit.
    void sample(RunSample& out) const;
    // The world's fixed geoms: the ground and the course's solids. Throws on a shape a
    // recording cannot describe.
    std::vector<Obstacle> obstacles() const;
    double time_s() const { return data_->time; }
    float steering_angle_rad() const { return steering_angle_rad_; }
    const Valves& valves() const { return valves_; }
    const AirTank& tank() const { return tank_; }
    // Sets the air left. Where air has weight the car keeps its centre of mass's velocity.
    void set_air_kg(float air_kg);
    void set_wind_direction(float yaw_rad) { wind_.set_direction(yaw_rad); }
    // Blows `wind` from now on, its gusts from the start. Throws, keeping the wind it had,
    // on a negative or non-finite speed, a time constant of zero or less, or a non-finite
    // direction.
    void set_wind(const WindSetting& wind);
    // MuJoCo's generalised positions and the scene they belong to, for renderers.
    std::vector<double> qpos() const;
    std::string scene_xml() const { return model_.scene_xml(); }
    // For tests and tools that need MuJoCo's own quantities.
    const CarModel& model() const { return model_; }
    const mjData& mujoco_data() const { return *data_; }

private:
    // One MuJoCo step of `dt_s`, with the car's rules applied before and after it.
    void advance(const Throttles& throttles, double pedal, double steer, float dt_s);
    void drive(double pedal, double steer, float dt_s);
    void apply_body_forces();
    Vec3 tyre_roll_correction() const;
    Vec3 sideways_grip(int contact_index, const WheelIds& wheel, double sign) const;
    // The force of a contact on its second geom, in the world frame (MuJoCo axes).
    Vec3 contact_force(int contact_index) const;
    // The distance a contact is reported with (see `GroundContact::distance_m`).
    double contact_distance_m(int contact_index) const;
    // A contact between a part of the car and the ground or a fixed solid.
    struct FixedContact {
        int car_geom;
        // Turns MuJoCo's normal and force, which are those on the second geom, into the
        // ones on the car.
        double sign;
    };
    std::optional<FixedContact> fixed_contact(int contact_index) const;
    CarPart car_part(int geom) const;
    float apply_thrust(const Throttles& commanded, float gate, float dt_s);
    // The tank gate and exhaust speed now (`AirTank::flow`). The ground is at sea level.
    NozzleFlow air_flow() const;
    float altitude_m() const;
    void set_suspension(std::size_t wheel);
    // Gives each tyre the car's grip, or the least of the patches under its wheel's centre
    // if that is less. The tyres have priority, so the ground adds nothing to it.
    void grip_tyres();
    void set_wheel_drive(std::size_t wheel, const WheelCommand& command, bool touching);
    void check_health() const;

    bool is_upright() const;
    std::array<bool, kWheelCount> wheels_touching() const;
    Vec3 to_body(const Vec3& world_mujoco) const;

    void set_car(const std::optional<DrawnCar>& car);
    void set_course(std::span<const Solid> course, const std::optional<DrawnCar>& car);
    // The car without its tank's gas, as it was just built.
    void weigh();
    // Puts the tank's gas into the car: MuJoCo's model and the figures below. Does nothing
    // where air has no weight.
    void load_gas();
    void set_mass(const MassProperties& mass);
    // Gives the centre of mass `velocity`, world frame (MuJoCo axes).
    void set_com_velocity(const Vec3& velocity);
    // The centre of mass's velocity, world frame (MuJoCo axes).
    Vec3 com_velocity() const;
    // How much faster the centre of mass moves than the chassis origin, world frame.
    Vec3 com_lever_velocity() const;

    // The configs' car. A drawn car changes only the members after `pressure_`, and the
    // model; the springs stay those of this car without gas, however heavy the car is.
    VehicleConfig vehicle_;
    ModeConfig plain_mode_;
    // The second air model, if modes.toml has it.
    std::optional<PressureAir> pressure_;
    ThrusterConfig thrusters_;
    float friction_slip_;
    ModeConfig mode_;
    // From the chassis origin to the centre of mass, body frame (MuJoCo axes): now, and
    // without the tank's gas.
    Vec3 com_m_{};
    Vec3 dry_com_m_{};
    bool drawn_ = false;
    bool on_course_ = false;
    std::vector<GripPatch> patches_;
    // The whole car's, joints at zero: as of the latest reset without gas, and now; and
    // the Cholesky factor of the inertia now, for `push`.
    MassProperties dry_;
    MassProperties mass_;
    std::array<double, 9> inertia_factor_{};
    int steps_per_tick_;
    CarModel model_;
    DataPtr data_;
    Wind wind_;
    Valves valves_;
    AirTank tank_;
    float steering_angle_rad_ = 0.0F;
    // Torque for the next step, from the tyre forces of the last one (MuJoCo axes).
    Vec3 roll_correction_n_m_{};
};

}  // namespace ninelives

// The car's step: the game's rules turned into MuJoCo forces, limits and constraints.
#include "ninelives/simulator.hpp"

#include <algorithm>
#include <cmath>
#include <string>

#include "ninelives/error.hpp"

namespace ninelives {
namespace {

Vec3 read3(const mjtNum* values) { return {values[0], values[1], values[2]}; }

// The chassis' rotation matrix (body to world, row major) from qpos.
std::array<double, 9> rotation_matrix(const mjtNum* quat_wxyz) {
    std::array<double, 9> matrix{};
    mju_quat2Mat(matrix.data(), quat_wxyz);
    return matrix;
}

Vec3 rotate(const std::array<double, 9>& m, const Vec3& v) {
    return {m[0] * v[0] + m[1] * v[1] + m[2] * v[2], m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
            m[6] * v[0] + m[7] * v[1] + m[8] * v[2]};
}

Vec3 unrotate(const std::array<double, 9>& m, const Vec3& v) {
    return {m[0] * v[0] + m[3] * v[1] + m[6] * v[2], m[1] * v[0] + m[4] * v[1] + m[7] * v[2],
            m[2] * v[0] + m[5] * v[1] + m[8] * v[2]};
}

Vec3 cross(const Vec3& a, const Vec3& b) {
    return {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]};
}

// MuJoCo stores w, x, y, z in its own axes.
Quat to_repo_quat(const mjtNum* wxyz) {
    const Vec3 axis = to_repo({wxyz[1], wxyz[2], wxyz[3]});
    return {axis[0], axis[1], axis[2], wxyz[0]};
}

std::optional<PressureAir> pressure_air_of(std::string_view modes_toml) {
    std::optional<PressureAirConfig> config = parse_pressure_air(modes_toml);
    if (!config) {
        return std::nullopt;
    }
    return PressureAir(std::move(*config));
}

std::optional<Vec3> gas_centre_of(const std::optional<PressureAir>& air) {
    if (!air) {
        return std::nullopt;
    }
    return air->tank_centre_m();
}

// A mesh's vertices in its geom's own frame: the compiler moves them to the mesh's centre
// and folds that move into the geom's pose.
std::vector<Vec3> mesh_points(const mjModel& model, int mesh) {
    const float* vertex = model.mesh_vert + 3 * model.mesh_vertadr[mesh];
    std::vector<Vec3> points(static_cast<std::size_t>(model.mesh_vertnum[mesh]));
    for (Vec3& point : points) {
        point = to_repo({vertex[0], vertex[1], vertex[2]});
        vertex += 3;
    }
    return points;
}

double clamped_input(double value, const char* name) {
    if (!std::isfinite(value)) {
        throw Error(std::string(name) + " must be a finite number");
    }
    return std::clamp(value, -1.0, 1.0);
}

template <std::size_t N>
void require_finite(const std::array<double, N>& values, const char* name) {
    for (const double value : values) {
        if (!std::isfinite(value)) {
            throw Error(std::string(name) + " must hold finite numbers");
        }
    }
}

void require_usable(std::span<const GripPatch> patches) {
    const auto finite = [](double value) { return std::isfinite(value); };
    const auto above_zero = [](double value) { return std::isfinite(value) && value > 0.0; };
    for (std::size_t i = 0; i < patches.size(); ++i) {
        const GripPatch& patch = patches[i];
        if (!std::all_of(patch.pos_m.begin(), patch.pos_m.end(), finite) ||
            !finite(patch.yaw_rad) || !above_zero(patch.length_m) ||
            !above_zero(patch.width_m) || !above_zero(patch.grip)) {
            throw Error("patch_" + std::to_string(i) +
                        ": a patch needs a finite place and heading, and a length, width and "
                        "grip above zero");
        }
    }
}

// Whether `point_m` (repo axes), seen from above, is on the patch.
bool covers(const GripPatch& patch, const Vec3& point_m) {
    const double x_m = point_m[0] - patch.pos_m[0];
    const double z_m = point_m[2] - patch.pos_m[2];
    const double along_m = x_m * std::cos(patch.yaw_rad) - z_m * std::sin(patch.yaw_rad);
    const double across_m = x_m * std::sin(patch.yaw_rad) + z_m * std::cos(patch.yaw_rad);
    return along_m >= 0.0 && along_m <= patch.length_m &&
           std::abs(across_m) <= patch.width_m / 2.0;
}

// A wheel whose axle is within this of a surface's normal lies flat on it, with nothing left
// along the surface to give a sideways direction. A solid's face can meet a tyre's flat
// side squarely, so there it is about 6 degrees. The ground keeps the exact case only: a
// wider one changes how a car lying on its side slides.
constexpr double kFlatOnSolid = 0.1;
constexpr double kFlatOnGround = 1e-9;

int checked_steps_per_tick(int steps) {
    if (steps < 1) {
        throw Error("mujoco_steps_per_tick must be at least 1, not " + std::to_string(steps));
    }
    return steps;
}

}  // namespace

Simulator::Simulator(const SimulatorSetup& setup)
    : vehicle_(parse_vehicle_config(setup.vehicle_toml)),
      plain_mode_(parse_mode_config(setup.modes_toml, setup.mode)),
      pressure_(pressure_air_of(setup.modes_toml)),
      thrusters_(vehicle_.thrusters),
      friction_slip_(vehicle_.wheels.friction_slip),
      mode_(plain_mode_),
      steps_per_tick_(checked_steps_per_tick(setup.mujoco_steps_per_tick)),
      model_(setup.urdf, vehicle_,
             static_cast<double>(kPhysicsDtS) / static_cast<double>(steps_per_tick_),
             setup.scene, gas_centre_of(pressure_)),
      data_(mj_makeData(&model_.mujoco())),
      wind_(parse_wind_config(setup.scenarios_toml, setup.wind), setup.seed),
      tank_(mode_) {
    if (!data_) {
        throw Error("MuJoCo could not allocate the simulation state");
    }
    reset();
}

Simulator::Simulator(const Simulator& other)
    : vehicle_(other.vehicle_),
      plain_mode_(other.plain_mode_),
      pressure_(other.pressure_),
      thrusters_(vehicle_.thrusters),
      friction_slip_(vehicle_.wheels.friction_slip),
      mode_(plain_mode_),
      steps_per_tick_(other.steps_per_tick_),
      model_(other.model_),
      data_(mj_makeData(&model_.mujoco())),
      wind_(other.wind_),
      tank_(mode_) {
    if (!data_) {
        throw Error("MuJoCo could not allocate the simulation state");
    }
    reset();
}

void Simulator::set_wind(const WindSetting& wind) {
    const WindLevelConfig& level = wind.level;
    const bool speeds_fit = std::isfinite(level.mean_speed_m_s) && level.mean_speed_m_s >= 0.0F &&
                            std::isfinite(level.gust_std_m_s) && level.gust_std_m_s >= 0.0F;
    if (!speeds_fit || !std::isfinite(level.gust_time_constant_s) ||
        !(level.gust_time_constant_s > 0.0F)) {
        throw Error(
            "wind needs finite speeds of at least 0 and a gust time constant above 0");
    }
    Wind next(level, wind.seed);
    next.set_direction(wind.direction_yaw_rad);
    wind_ = next;
}

void Simulator::reset() {
    const double height_m = static_cast<double>(vehicle_.wheels.suspension_rest_length_m) +
                            static_cast<double>(vehicle_.wheels.radius_m);
    reset(Pose{.position_m = {0.0, height_m, 0.0}});
}

void Simulator::reset(const Pose& pose, const std::optional<DrawnCar>& car,
                      std::span<const Solid> course, std::span<const GripPatch> patches) {
    require_usable(patches);
    set_car(car);
    if (on_course_ || !course.empty()) {
        set_course(course, car);
    }
    patches_.assign(patches.begin(), patches.end());
    reset(pose);
}

void Simulator::set_course(std::span<const Solid> course, const std::optional<DrawnCar>& car) {
    CarModel next = model_.with_course(course);
    DataPtr data(mj_makeData(&next.mujoco()));
    if (!data) {
        throw Error("MuJoCo could not allocate the simulation state");
    }
    // `set_car` has built this car once, so it cannot be refused here.
    if (car) {
        next.apply(*car, *data);
    }
    model_ = std::move(next);
    data_ = std::move(data);
    on_course_ = !course.empty();
}

void Simulator::set_car(const std::optional<DrawnCar>& car) {
    // A plain car that stays plain is left alone.
    if (!car && !drawn_) {
        return;
    }
    if (car) {
        model_.apply(*car, *data_);
    } else {
        model_.restore();
    }
    drawn_ = car.has_value();
    thrusters_ = vehicle_.thrusters;
    friction_slip_ = vehicle_.wheels.friction_slip;
    mode_ = plain_mode_;
    dry_com_m_ = {};
    if (!car) {
        return;
    }
    thrusters_.max_force_n = car->max_force_n;
    thrusters_.valve_time_constant_s = car->valve_time_constant_s;
    friction_slip_ = car->friction_slip;
    mode_.thrust_scale = car->thrust_scale;
    mode_.unlimited_air = car->unlimited_air;
    mode_.tank_capacity_kg = car->tank_capacity_kg;
    dry_com_m_ = to_mujoco(
        {car->center_of_mass_m[0], car->center_of_mass_m[1], car->center_of_mass_m[2]});
}

DrawnCar Simulator::current_car() const {
    const mjModel& model = model_.mujoco();
    const Vec3 centre = to_repo(dry_.centre_m);
    const CarIds& ids = model_.ids();
    DrawnCar car{};
    car.mass_kg = static_cast<float>(dry_.mass_kg);
    car.center_of_mass_m = {static_cast<float>(centre[0]), static_cast<float>(centre[1]),
                            static_cast<float>(centre[2])};
    // MuJoCo's x, y, z are roll, pitch and yaw.
    car.inertia_kg_m2 = {static_cast<float>(dry_.inertia_kg_m2[0]),
                         static_cast<float>(dry_.inertia_kg_m2[8]),
                         static_cast<float>(dry_.inertia_kg_m2[4])};
    car.max_force_n = thrusters_.max_force_n;
    car.valve_time_constant_s = thrusters_.valve_time_constant_s;
    car.friction_slip = friction_slip_;
    car.ground_friction = static_cast<float>(model.geom_friction[3 * ids.ground_geom]);
    car.thrust_scale = mode_.thrust_scale;
    car.unlimited_air = mode_.unlimited_air;
    car.tank_capacity_kg = mode_.tank_capacity_kg;
    return car;
}

Vec3 Simulator::com_lever_velocity() const {
    const mjtNum* qpos = data_->qpos + model_.ids().root_qpos;
    const Vec3 spin = read3(data_->qvel + model_.ids().root_dof + 3);
    return rotate(rotation_matrix(qpos + 3), cross(spin, com_m_));
}

Vec3 Simulator::com_velocity() const {
    Vec3 velocity = read3(data_->qvel + model_.ids().root_dof);
    const Vec3 lever = com_lever_velocity();
    for (std::size_t k = 0; k < 3; ++k) {
        velocity[k] += lever[k];
    }
    return velocity;
}

void Simulator::reset(const Pose& pose) {
    require_finite(pose.position_m, "position_m");
    require_finite(pose.rotation_xyzw, "rotation_xyzw");
    require_finite(pose.linear_velocity_m_s, "linear_velocity_m_s");
    require_finite(pose.angular_velocity_rad_s, "angular_velocity_rad_s");
    require_finite(std::array{pose.wheel_spin_rad_s}, "wheel_spin_rad_s");
    const Quat& q = pose.rotation_xyzw;
    const double length = std::sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
    if (length < 1e-6) {
        throw Error("rotation_xyzw must not be all zero");
    }

    mjModel& model = model_.mujoco();
    weigh();
    tank_ = AirTank(mode_);
    if (pressure_) {
        model_.weigh_gas(static_cast<double>(mode_.tank_capacity_kg), *data_);
        load_gas();
    }
    mj_resetData(&model, data_.get());
    const CarIds& ids = model_.ids();
    mjtNum* qpos = data_->qpos + ids.root_qpos;
    mjtNum* qvel = data_->qvel + ids.root_dof;
    const Vec3 position = to_mujoco(pose.position_m);
    const Vec3 axis = to_mujoco({q[0] / length, q[1] / length, q[2] / length});
    std::copy(position.begin(), position.end(), qpos);
    qpos[3] = q[3] / length;
    std::copy(axis.begin(), axis.end(), qpos + 4);
    // A free joint's angular velocity is in the body frame.
    const Vec3 angular = to_body(to_mujoco(pose.angular_velocity_rad_s));
    std::copy(angular.begin(), angular.end(), qvel + 3);
    // The pose gives the centre of mass's velocity; the joint moves the chassis origin.
    set_com_velocity(to_mujoco(pose.linear_velocity_m_s));

    wind_.restart();
    valves_.close_all();
    steering_angle_rad_ = 0.0F;
    roll_correction_n_m_ = {};
    for (const int equality : ids.steering_equality) {
        model.eq_data[equality * mjNEQDATA] = 0.0;
    }
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        set_suspension(wheel);
        model.dof_frictionloss[ids.wheels[wheel].spin_dof] = 0.0;
        data_->qvel[ids.wheels[wheel].spin_dof] = pose.wheel_spin_rad_s;
    }
    grip_tyres();
    // Fills the sensors and suspension forces the first step reads.
    mj_forward(&model, data_.get());
    check_health();
}

void Simulator::weigh() {
    dry_ = model_.mass_properties(*data_);
    com_m_ = dry_com_m_;
    set_mass(dry_);
}

void Simulator::load_gas() {
    if (!pressure_) {
        return;
    }
    const double gas_kg = static_cast<double>(tank_.air_kg());
    const Vec3 tank = to_mujoco(pressure_->tank_centre_m());
    model_.set_gas(gas_kg);
    set_mass(with_point_mass(dry_, gas_kg, tank));
    com_m_ = with_point_mass({.mass_kg = dry_.mass_kg, .centre_m = dry_com_m_}, gas_kg, tank)
                 .centre_m;
}

void Simulator::set_mass(const MassProperties& mass) {
    mass_ = mass;
    inertia_factor_ = mass_.inertia_kg_m2;
    if (mju_cholFactor(inertia_factor_.data(), 3, 0.0) != 3) {
        throw Error("the car's inertia is not that of a solid body");
    }
}

void Simulator::push(const Vec3& impulse_n_s, const Vec3& angular_n_m_s) {
    require_finite(impulse_n_s, "impulse_n_s");
    require_finite(angular_n_m_s, "angular_n_m_s");
    mjtNum* qvel = data_->qvel + model_.ids().root_dof;
    Vec3 linear = com_velocity();
    const Vec3 impulse = to_mujoco(impulse_n_s);
    for (std::size_t k = 0; k < 3; ++k) {
        linear[k] += impulse[k] / mass_.mass_kg;
    }
    // A free joint's angular velocity is in the body frame, as the inertia is.
    const Vec3 angular = to_body(to_mujoco(angular_n_m_s));
    Vec3 spin_change{};
    mju_cholSolve(spin_change.data(), inertia_factor_.data(), angular.data(), 3);
    for (std::size_t k = 0; k < 3; ++k) {
        qvel[3 + k] += spin_change[k];
    }
    set_com_velocity(linear);
}

void Simulator::set_com_velocity(const Vec3& velocity) {
    mjtNum* qvel = data_->qvel + model_.ids().root_dof;
    const Vec3 lever = com_lever_velocity();
    for (std::size_t k = 0; k < 3; ++k) {
        qvel[k] = velocity[k] - lever[k];
    }
}

void Simulator::set_air_kg(float air_kg) {
    const Vec3 velocity = com_velocity();
    tank_.set_air_kg(air_kg);
    if (pressure_) {
        load_gas();
        set_com_velocity(velocity);
    }
}

void Simulator::step(const Controls& controls,
                     const std::function<void()>& after_mujoco_step) {
    const double pedal = clamped_input(controls.pedal, "pedal");
    const double steer = clamped_input(controls.steer, "steer");
    wind_.step(kPhysicsDtS);
    const float dt_s = kPhysicsDtS / static_cast<float>(steps_per_tick_);
    for (int i = 0; i < steps_per_tick_; ++i) {
        advance(controls.throttles, pedal, steer, dt_s);
        if (after_mujoco_step) {
            after_mujoco_step();
        }
    }
}

void Simulator::advance(const Throttles& throttles, double pedal, double steer, float dt_s) {
    drive(pedal, steer, dt_s);
    apply_body_forces();
    const NozzleFlow flow = air_flow();
    const float thrust_n = apply_thrust(throttles, flow.gate, dt_s);
    mj_step(&model_.mujoco(), data_.get());
    check_health();
    roll_correction_n_m_ = tyre_roll_correction();

    std::size_t wheels_down = 0;
    for (const bool touching : wheels_touching()) {
        wheels_down += touching ? 1 : 0;
    }
    tank_.use_air(thrust_n, flow.exhaust_speed_m_s, dt_s);
    tank_.refill(wheels_down, dt_s);
    // The gas that left had the tank's velocity, so the car keeps its own.
    load_gas();
}

NozzleFlow Simulator::air_flow() const {
    return tank_.flow(pressure_, altitude_m(), vehicle_.thrusters.exhaust_speed_m_s);
}

float Simulator::altitude_m() const {
    return static_cast<float>(data_->qpos[model_.ids().root_qpos + 2]);
}

void Simulator::drive(double pedal, double steer, float dt_s) {
    const std::array<double, 9> rotation =
        rotation_matrix(data_->qpos + model_.ids().root_qpos + 3);
    const auto forward_speed_m_s = static_cast<float>(unrotate(rotation, com_velocity())[0]);

    steering_angle_rad_ =
        next_steering_angle(vehicle_.steering, steering_angle_rad_, static_cast<float>(steer),
                            forward_speed_m_s, dt_s);
    for (const int equality : model_.ids().steering_equality) {
        model_.mujoco().eq_data[equality * mjNEQDATA] = static_cast<double>(steering_angle_rad_);
    }

    grip_tyres();
    const WheelCommand command =
        engine_and_brake(vehicle_.drive, static_cast<float>(pedal), forward_speed_m_s);
    const std::array<bool, kWheelCount> touching = wheels_touching();
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        set_suspension(wheel);
        set_wheel_drive(wheel, command, touching[wheel]);
    }
}

void Simulator::grip_tyres() {
    mjModel& model = model_.mujoco();
    if (!patches_.empty()) {
        // Where the wheels are for the contacts the coming step finds.
        mj_kinematics(&model, data_.get());
    }
    for (const WheelIds& wheel : model_.ids().wheels) {
        const Vec3 centre_m = to_repo(read3(data_->xpos + 3 * wheel.body));
        double grip = static_cast<double>(friction_slip_);
        for (const GripPatch& patch : patches_) {
            if (covers(patch, centre_m)) {
                grip = std::min(grip, patch.grip);
            }
        }
        model.geom_friction[3 * wheel.tyre_geom] = grip;
    }
}

// Spring and damper (SPEC §7.3), plus the bump stop past its start. MuJoCo computes
// bias0 + bias1 * compression + bias2 * speed and clamps it to the force limit.
void Simulator::set_suspension(std::size_t wheel) {
    const WheelConfig& wheels = vehicle_.wheels;
    const WheelIds& ids = model_.ids().wheels[wheel];
    mjModel& model = model_.mujoco();
    const double mass_kg = static_cast<double>(vehicle_.dry_mass_kg);
    const double compression_m = data_->qpos[ids.suspension_qpos];
    const bool compressing = data_->qvel[ids.suspension_dof] > 0.0;
    const float damping_per_kg = compressing ? wheels.suspension_compression_damping_per_kg
                                             : wheels.suspension_relaxation_damping_per_kg;
    double stiffness = static_cast<double>(wheels.suspension_stiffness_per_kg) * mass_kg;
    double offset_n = 0.0;
    const double bump_start_m = static_cast<double>(wheels.bump_stop_start_m);
    if (compression_m > bump_start_m) {
        const double bump_stiffness =
            static_cast<double>(wheels.bump_stop_rate_per_kg) * mass_kg;
        stiffness += bump_stiffness;
        offset_n = bump_stiffness * bump_start_m;
    }
    mjtNum* bias = model.actuator_biasprm + ids.suspension_actuator * mjNBIAS;
    bias[0] = offset_n;
    bias[1] = -stiffness;
    bias[2] = -static_cast<double>(damping_per_kg) * mass_kg;
}

// The engine only pushes through a tyre on the ground, and no harder than it can grip.
// The brake is joint friction: it opposes the spin and never reverses it.
void Simulator::set_wheel_drive(std::size_t wheel, const WheelCommand& command,
                                bool touching) {
    const WheelIds& ids = model_.ids().wheels[wheel];
    mjModel& model = model_.mujoco();
    const double radius_m = static_cast<double>(vehicle_.wheels.radius_m);
    double force_n = 0.0;
    if (touching) {
        const int output = model.actuator_outadr[ids.suspension_actuator];
        const double grip_n = model.geom_friction[3 * ids.tyre_geom] *
                              -data_->actuator_force[output];
        force_n = std::clamp(static_cast<double>(command.engine_force_n), -grip_n, grip_n);
    }
    data_->qfrc_applied[ids.spin_dof] = force_n * radius_m;
    model.dof_frictionloss[ids.spin_dof] =
        static_cast<double>(command.brake_impulse_n_s) * kPhysicsHz * radius_m;
}

// Air drag, plus the tyre roll correction. SPEC §7.2: F_i = -0.5 * rho * CdA_i * |v| * v_i
// along each body axis, v the car's velocity through the air, at the centre of pressure.
void Simulator::apply_body_forces() {
    const CarIds& ids = model_.ids();
    const std::array<double, 9> rotation = rotation_matrix(data_->qpos + ids.root_qpos + 3);
    const Vec3 ground_velocity = com_velocity();
    const std::array<float, 3> wind = wind_.velocity_m_s();
    const Vec3 wind_velocity = to_mujoco({wind[0], wind[1], wind[2]});
    Vec3 air_velocity{};
    for (std::size_t i = 0; i < 3; ++i) {
        air_velocity[i] = ground_velocity[i] - wind_velocity[i];
    }
    const Vec3 body_velocity = to_repo(unrotate(rotation, air_velocity));
    const double speed = std::hypot(body_velocity[0], body_velocity[1], body_velocity[2]);
    const DragConfig& drag = vehicle_.drag;
    // The pressure model's atmosphere takes the place of the config's one density.
    const float density_kg_m3 =
        pressure_ ? pressure_->air_density_kg_m3(altitude_m()) : drag.air_density_kg_m3;
    Vec3 drag_body{};
    Vec3 pressure_body{};
    for (std::size_t i = 0; i < 3; ++i) {
        drag_body[i] = -0.5 * static_cast<double>(density_kg_m3) *
                       static_cast<double>(drag.drag_area_m2[i]) * speed * body_velocity[i];
        pressure_body[i] = static_cast<double>(drag.center_of_pressure_offset_m[i]);
    }
    const Vec3 force = rotate(rotation, to_mujoco(drag_body));
    // MuJoCo applies xfrc at the chassis link's own centre of mass, not at the car's.
    const mjtNum* link_com = model_.mujoco().body_ipos + 3 * ids.chassis_body;
    // The centre of pressure is a point on the bodywork, measured from the centre of mass
    // without gas, so it stays put as the tank empties.
    Vec3 arm = to_mujoco(pressure_body);
    for (std::size_t i = 0; i < 3; ++i) {
        arm[i] += dry_com_m_[i] - link_com[i];
    }
    Vec3 torque = cross(rotate(rotation, arm), force);
    for (std::size_t i = 0; i < 3; ++i) {
        torque[i] += roll_correction_n_m_[i];
    }
    mjtNum* applied = data_->xfrc_applied + 6 * ids.chassis_body;
    std::copy(force.begin(), force.end(), applied);
    std::copy(torque.begin(), torque.end(), applied + 3);
}

// The torque that takes back the part of each tyre's sideways force that would roll the
// car more than the game's tyres do (kTyreRollInfluence). Uses the contacts and poses of
// the step just taken.
Vec3 Simulator::tyre_roll_correction() const {
    const CarIds& ids = model_.ids();
    Vec3 torque{};
    if (!is_upright()) {
        return torque;
    }
    const mjtNum* body = data_->xmat + 9 * ids.chassis_body;
    const Vec3 up = {body[2], body[5], body[8]};
    Vec3 centre = read3(data_->xpos + 3 * ids.chassis_body);
    for (std::size_t k = 0; k < 3; ++k) {
        centre[k] += body[3 * k] * com_m_[0] + body[3 * k + 1] * com_m_[1] +
                     body[3 * k + 2] * com_m_[2];
    }
    for (int i = 0; i < data_->ncon; ++i) {
        const mjContact& contact = data_->contact[i];
        for (const WheelIds& wheel : ids.wheels) {
            const bool tyre_first = contact.geom[0] == wheel.tyre_geom;
            const bool tyre_second = contact.geom[1] == wheel.tyre_geom;
            const int other = tyre_first ? contact.geom[1] : contact.geom[0];
            const bool fixed = model_.mujoco().geom_bodyid[other] == 0;
            if ((!tyre_first && !tyre_second) || !fixed) {
                continue;
            }
            const Vec3 sideways_n = sideways_grip(i, wheel, tyre_second ? 1.0 : -1.0);
            double height_m = 0.0;
            for (std::size_t k = 0; k < 3; ++k) {
                height_m += up[k] * (contact.pos[k] - centre[k]);
            }
            const Vec3 moment =
                cross({up[0] * height_m, up[1] * height_m, up[2] * height_m}, sideways_n);
            for (std::size_t k = 0; k < 3; ++k) {
                torque[k] -= (1.0 - kTyreRollInfluence) * moment[k];
            }
        }
    }
    return torque;
}

// The part of a contact's friction on the tyre that lies along its axle, flat on the
// surface touched. The push straight out of the surface is not grip: on a wall it can lie
// along the axle. MuJoCo reports the force on the second geom, in the contact's own frame,
// whose first axis is the surface normal.
Vec3 Simulator::sideways_grip(int contact_index, const WheelIds& wheel, double sign) const {
    const mjtNum* normal = data_->contact[contact_index].frame;
    const mjtNum* axes = data_->xmat + 9 * wheel.body;
    Vec3 axle = {axes[1], axes[4], axes[7]};
    const double out = axle[0] * normal[0] + axle[1] * normal[1] + axle[2] * normal[2];
    for (std::size_t k = 0; k < 3; ++k) {
        axle[k] -= out * normal[k];
    }
    const double length = std::hypot(axle[0], axle[1], axle[2]);
    const bool on_ground = data_->contact[contact_index].geom[0] == model_.ids().ground_geom ||
                           data_->contact[contact_index].geom[1] == model_.ids().ground_geom;
    if (length < (on_ground ? kFlatOnGround : kFlatOnSolid)) {
        return {};
    }
    const Vec3 force_n = contact_force(contact_index);
    double along_n = 0.0;
    for (std::size_t k = 0; k < 3; ++k) {
        axle[k] /= length;
        along_n += sign * force_n[k] * axle[k];
    }
    return {axle[0] * along_n, axle[1] * along_n, axle[2] * along_n};
}

// MuJoCo reports it in the contact's own frame.
Vec3 Simulator::contact_force(int contact_index) const {
    const mjContact& contact = data_->contact[contact_index];
    std::array<mjtNum, 6> local{};
    mj_contactForce(&model_.mujoco(), data_.get(), contact_index, local.data());
    Vec3 world{};
    for (std::size_t k = 0; k < 3; ++k) {
        world[k] = contact.frame[k] * local[0] + contact.frame[3 + k] * local[1] +
                   contact.frame[6 + k] * local[2];
    }
    return world;
}

// Moves the valves and sets each thruster's push; returns the total for the air tank.
float Simulator::apply_thrust(const Throttles& commanded, float gate, float dt_s) {
    const float multiplier = mode_.thrust_scale * gate;
    valves_.update(commanded, dt_s, thrusters_.valve_time_constant_s);
    const mjModel& model = model_.mujoco();
    float total_n = 0.0F;
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        const float push_n =
            thrusters_.max_force_n[i] * (valves_.effective()[i] * multiplier);
        data_->ctrl[model.actuator_ctrladr[model_.ids().thruster_actuator[i]]] =
            static_cast<double>(push_n);
        total_n += push_n;
    }
    return total_n;
}

void Simulator::check_health() const {
    for (const mjtWarning warning : {mjWARN_BADQPOS, mjWARN_BADQVEL, mjWARN_BADQACC,
                                     mjWARN_BADCTRL, mjWARN_CONTACTFULL, mjWARN_CNSTRFULL}) {
        if (data_->warning[warning].number > 0) {
            throw SimulationFault(warning, data_->time);
        }
    }
}

// Below this the car is on its side or roof, and a wheel contact does not count.
bool Simulator::is_upright() const {
    return rotation_matrix(data_->qpos + model_.ids().root_qpos + 3)[8] > 0.0;
}

std::array<bool, kWheelCount> Simulator::wheels_touching() const {
    std::array<bool, kWheelCount> touching{};
    if (!is_upright()) {
        return touching;
    }
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        touching[wheel] = data_->sensordata[model_.ids().wheels[wheel].contact_sensor] > 0.0;
    }
    return touching;
}

Vec3 Simulator::to_body(const Vec3& world_mujoco) const {
    return unrotate(rotation_matrix(data_->qpos + model_.ids().root_qpos + 3), world_mujoco);
}

Pose Simulator::pose() const {
    const CarIds& ids = model_.ids();
    const mjtNum* qpos = data_->qpos + ids.root_qpos;
    const mjtNum* qvel = data_->qvel + ids.root_dof;
    const Vec3 angular = rotate(rotation_matrix(qpos + 3), read3(qvel + 3));
    return {to_repo(read3(qpos)), to_repo_quat(qpos + 3), to_repo(com_velocity()),
            to_repo(angular)};
}

CarState Simulator::car_state() const {
    const CarIds& ids = model_.ids();
    const mjtNum* qvel = data_->qvel + ids.root_dof;
    return {
        to_repo(to_body({0.0, 0.0, -1.0})),
        to_repo(read3(qvel + 3)),
        to_repo(to_body(com_velocity())),
        std::clamp(data_->qpos[ids.root_qpos + 2], 0.0, kMaxHeightM),
        wheels_touching(),
        mode_.thrust_scale,
        air_flow().gate,
    };
}

Sensors Simulator::sensors() const {
    const CarIds& ids = model_.ids();
    Sensors reading{};
    reading.accelerometer_m_s2 = to_repo(read3(data_->sensordata + ids.accelerometer_sensor));
    reading.gyro_rad_s = to_repo(read3(data_->sensordata + ids.gyro_sensor));
    reading.orientation_xyzw = to_repo_quat(data_->sensordata + ids.orientation_sensor);
    reading.wheel_contact = wheels_touching();
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        reading.suspension_m[wheel] = data_->sensordata[ids.wheels[wheel].position_sensor];
        reading.suspension_m_s[wheel] = data_->sensordata[ids.wheels[wheel].velocity_sensor];
    }
    return reading;
}

std::optional<Simulator::FixedContact> Simulator::fixed_contact(int contact_index) const {
    const mjContact& contact = data_->contact[contact_index];
    const mjModel& model = model_.mujoco();
    const bool fixed_first = model.geom_bodyid[contact.geom[0]] == 0;
    if (!fixed_first && model.geom_bodyid[contact.geom[1]] != 0) {
        return std::nullopt;
    }
    return fixed_first ? FixedContact{contact.geom[1], 1.0}
                       : FixedContact{contact.geom[0], -1.0};
}

std::size_t Simulator::body_contacts(
    std::array<BodyContact, kMaxBodyContacts>& contacts) const {
    const CarIds& ids = model_.ids();
    const mjModel& model = model_.mujoco();
    contacts.fill({});
    std::size_t count = 0;
    for (int i = 0; i < data_->ncon; ++i) {
        const std::optional<FixedContact> found = fixed_contact(i);
        if (!found || model.geom_bodyid[found->car_geom] != ids.chassis_body) {
            continue;
        }
        if (count == contacts.size()) {
            throw Error("the body touches the ground and solids at more than " +
                        std::to_string(contacts.size()) + " points");
        }
        const mjContact& contact = data_->contact[i];
        // MuJoCo's normal points from the first geom to the second; ours from the car out.
        const Vec3 normal = {-found->sign * contact.frame[0], -found->sign * contact.frame[1],
                             -found->sign * contact.frame[2]};
        const bool solid =
            contact.geom[0] != ids.ground_geom && contact.geom[1] != ids.ground_geom;
        contacts[count] = {to_repo(read3(contact.pos)), to_repo(normal), contact_distance_m(i),
                           found->car_geom == ids.roof_geom, solid};
        ++count;
    }
    return count;
}

// A speculative contact pushes before the surfaces meet, and its `dist` is then worked
// back from the solver's equation (MuJoCo, computation/speculative). That step is the hit,
// and the last one to show the speed the car arrived at, so a push counts as touching.
double Simulator::contact_distance_m(int contact_index) const {
    std::array<mjtNum, 6> local{};
    mj_contactForce(&model_.mujoco(), data_.get(), contact_index, local.data());
    const double dist_m = data_->contact[contact_index].dist;
    return local[0] > 0.0 ? std::min(dist_m, 0.0) : dist_m;
}

CarPart Simulator::car_part(int geom) const {
    const CarIds& ids = model_.ids();
    constexpr std::array<CarPart, kWheelCount> kTyres{CarPart::tyre_fl, CarPart::tyre_fr,
                                                      CarPart::tyre_rl, CarPart::tyre_rr};
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        if (geom == ids.wheels[wheel].tyre_geom) {
            return kTyres[wheel];
        }
    }
    return geom == ids.roof_geom ? CarPart::roof : CarPart::body;
}

void Simulator::sample(RunSample& out) const {
    const CarIds& ids = model_.ids();
    const mjModel& model = model_.mujoco();
    const Pose at = pose();
    out.position_m = at.position_m;
    out.rotation_xyzw = at.rotation_xyzw;
    out.linear_velocity_m_s = at.linear_velocity_m_s;
    out.angular_velocity_rad_s = at.angular_velocity_rad_s;
    out.valve_opening = valves_.effective();
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        out.thrust_n[i] = data_->ctrl[model.actuator_ctrladr[ids.thruster_actuator[i]]];
    }
    out.air_kg = tank_.air_kg();
    out.air_used_kg = tank_.air_used_kg();
    out.tank_idle_s = tank_.idle_s();
    out.thrust_gate = air_flow().gate;
    out.steering_angle_rad = steering_angle_rad_;
    const Sensors reading = sensors();
    out.wheel_contact = reading.wheel_contact;
    out.suspension_m = reading.suspension_m;
    out.suspension_m_s = reading.suspension_m_s;
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        out.wheel_spin_rad_s[wheel] = data_->qvel[ids.wheels[wheel].spin_dof];
    }
    out.accelerometer_m_s2 = reading.accelerometer_m_s2;
    out.gyro_rad_s = reading.gyro_rad_s;
    out.orientation_xyzw = reading.orientation_xyzw;

    out.contact_count = 0;
    for (int i = 0; i < data_->ncon; ++i) {
        const std::optional<FixedContact> found = fixed_contact(i);
        if (!found) {
            continue;
        }
        if (out.contact_count == out.contacts.size()) {
            throw Error("the car touches the ground and solids at more than " +
                        std::to_string(out.contacts.size()) + " points");
        }
        const double sign = found->sign;
        const Vec3 force = contact_force(i);
        out.contacts[out.contact_count] = {
            car_part(found->car_geom), to_repo(read3(data_->contact[i].pos)),
            to_repo({sign * force[0], sign * force[1], sign * force[2]}),
            contact_distance_m(i)};
        ++out.contact_count;
    }
}

std::vector<Obstacle> Simulator::obstacles() const {
    const mjModel& model = model_.mujoco();
    std::vector<Obstacle> fixed;
    for (int geom = 0; geom < model.ngeom; ++geom) {
        if (model.geom_bodyid[geom] != 0) {
            continue;
        }
        const char* name = mj_id2name(&model, mjOBJ_GEOM, geom);
        const mjtNum* size = model.geom_size + 3 * geom;
        Obstacle obstacle{name == nullptr ? "" : name, Shape::plane,
                          to_repo(read3(model.geom_pos + 3 * geom)),
                          to_repo_quat(model.geom_quat + 4 * geom)};
        switch (model.geom_type[geom]) {
            case mjGEOM_PLANE:
                break;
            case mjGEOM_BOX:
                obstacle.shape = Shape::box;
                obstacle.half_size_m = {size[0], size[2], size[1]};
                break;
            case mjGEOM_MESH:
                obstacle.shape = Shape::hull;
                obstacle.points_m = mesh_points(model, model.geom_dataid[geom]);
                break;
            default:
                throw Error("a recording cannot describe the shape of world geom " +
                            std::to_string(geom));
        }
        fixed.push_back(std::move(obstacle));
    }
    return fixed;
}

std::vector<double> Simulator::qpos() const {
    return {data_->qpos, data_->qpos + model_.mujoco().nq};
}

}  // namespace ninelives

// Builds the MuJoCo model: the URDF, then everything the URDF cannot say, added through
// mjSpec before compiling.
#include "ninelives/car_model.hpp"

#include <algorithm>
#include <cmath>
#include <span>
#include <string_view>
#include <variant>
#include <vector>

#include "ninelives/error.hpp"

namespace ninelives {
namespace {

constexpr int kErrorSize = 1024;
// The URDF's masses are rounded to a few decimals, so their sum is not exact.
constexpr double kMassToleranceKg = 0.01;

SpecPtr parse_urdf(const std::string& urdf) {
    std::array<char, kErrorSize> error{};
    SpecPtr spec(mj_parseXMLString(urdf.c_str(), nullptr, error.data(), kErrorSize));
    if (!spec) {
        throw Error("car URDF could not be read: " + std::string(error.data()));
    }
    return spec;
}

mjsBody* body(mjSpec& spec, const std::string& name) {
    mjsBody* found = mjs_findBody(&spec, name.c_str());
    if (found == nullptr) {
        throw Error("car URDF has no link \"" + name + "\"");
    }
    return found;
}

void require_joint(const mjSpec& spec, const std::string& name) {
    if (mjs_findElement(&spec, mjOBJ_JOINT, name.c_str()) == nullptr) {
        throw Error("car URDF has no joint \"" + name + "\"");
    }
}

void set_name(mjsElement* element, const std::string& name) {
    if (mjs_setName(element, name.c_str()) != 0) {
        throw Error("MuJoCo could not name \"" + name + "\"");
    }
}

std::string wheel_part(std::string_view part, std::size_t wheel) {
    return std::string(part) + "_" + std::string(kWheelNames[wheel]);
}

void set_options(mjSpec& spec, double timestep_s) {
    spec.option.timestep = timestep_s;
    spec.option.gravity[0] = 0.0;
    spec.option.gravity[1] = 0.0;
    spec.option.gravity[2] = -static_cast<double>(kGravityMS2);
    // The suspension dampers are far too stiff for an explicit step, and the discrete
    // integrator also solves the tyre contacts with the damping included.
    spec.option.integrator = mjINT_DISCRETE;
    spec.option.cone = mjCONE_ELLIPTIC;
    // A diverged state must reach the caller as an error, not be reset quietly.
    spec.option.disableflags |= mjDSBL_AUTORESET;
}

// Car parts never touch each other (contype & conaffinity is 0 between them); the ground
// accepts them all.
void set_collisions(mjSpec& spec) {
    for (mjsElement* element = mjs_firstElement(&spec, mjOBJ_GEOM); element != nullptr;
         element = mjs_nextElement(&spec, element)) {
        mjs_asGeom(element)->conaffinity = 0;
    }
}

void set_response(mjsGeom& geom, const ContactResponse& response) {
    std::copy(response.solref.begin(), response.solref.end(), geom.solref);
    std::copy(response.solimp.begin(), response.solimp.end(), geom.solimp);
}

void set_body_contact(mjsGeom& geom, const ContactSettings& contact) {
    set_response(geom, contact.body);
    geom.friction[0] = contact.body_friction;
}

// Car parts never touch each other; fixed geoms accept them all.
void make_fixed(mjsGeom& geom, const ContactSettings& contact) {
    set_body_contact(geom, contact);
    geom.contype = 0;
    geom.conaffinity = 1;
}

void add_ground(mjSpec& spec, const ContactSettings& contact) {
    mjsGeom* ground = mjs_addGeom(body(spec, "world"), nullptr);
    set_name(ground->element, "ground");
    ground->type = mjGEOM_PLANE;
    // A plane is infinite for contacts; the sizes only set how much is drawn.
    ground->size[0] = 0.0;
    ground->size[1] = 0.0;
    ground->size[2] = 1.0;
    make_fixed(*ground, contact);
}

template <std::size_t N>
bool all_finite(const std::array<double, N>& values) {
    return std::all_of(values.begin(), values.end(),
                       [](double value) { return std::isfinite(value); });
}

void shape_geom(mjSpec&, mjsGeom& geom, const Box& box, const std::string& name) {
    const Vec3& half = box.half_size_m;
    const Quat& q = box.rotation_xyzw;
    const double length = std::sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
    if (!all_finite(box.centre_m) || !all_finite(half) || !all_finite(q) || !(length > 0.0) ||
        !(*std::min_element(half.begin(), half.end()) > 0.0)) {
        throw Error(name + ": a box needs finite numbers, positive sizes and a rotation");
    }
    const Vec3 centre = to_mujoco(box.centre_m);
    const Vec3 axis = to_mujoco({q[0] / length, q[1] / length, q[2] / length});
    geom.type = mjGEOM_BOX;
    std::copy(centre.begin(), centre.end(), geom.pos);
    geom.quat[0] = q[3] / length;
    std::copy(axis.begin(), axis.end(), geom.quat + 1);
    geom.size[0] = half[0];
    geom.size[1] = half[2];
    geom.size[2] = half[1];
}

void shape_geom(mjSpec& spec, mjsGeom& geom, const Hull& hull, const std::string& name) {
    if (hull.points_m.size() < 4 ||
        !std::all_of(hull.points_m.begin(), hull.points_m.end(), all_finite<3>)) {
        throw Error(name + ": a hull needs at least four finite points");
    }
    std::vector<float> vertices;
    for (const Vec3& point : hull.points_m) {
        for (const double value : to_mujoco(point)) {
            vertices.push_back(static_cast<float>(value));
        }
    }
    mjsMesh* mesh = mjs_addMesh(&spec, nullptr);
    set_name(mesh->element, name);
    mjs_setFloat(mesh->uservert, vertices.data(), static_cast<int>(vertices.size()));
    geom.type = mjGEOM_MESH;
    mjs_setString(geom.meshname, name.c_str());
}

// Names the solids `kind`_0, `kind`_1 and so on.
void add_solids(mjSpec& spec, std::span<const Solid> solids, std::string_view kind,
                const ContactSettings& contact) {
    for (std::size_t i = 0; i < solids.size(); ++i) {
        const std::string name = std::string(kind) + "_" + std::to_string(i);
        mjsGeom* geom = mjs_addGeom(body(spec, "world"), nullptr);
        set_name(geom->element, name);
        make_fixed(*geom, contact);
        geom->margin = contact.early_margin_m;
        std::visit([&](const auto& solid) { shape_geom(spec, *geom, solid, name); },
                   solids[i]);
    }
}

void set_body_contacts(mjSpec& spec, const ContactSettings& contact) {
    const mjsBody* chassis = body(spec, "chassis");
    for (mjsElement* element = mjs_firstChild(chassis, mjOBJ_GEOM, 0); element != nullptr;
         element = mjs_nextChild(chassis, element, 0)) {
        mjsGeom* geom = mjs_asGeom(element);
        if (geom->contype != 0) {
            set_body_contact(*geom, contact);
        }
    }
}

void add_free_joint(mjSpec& spec) {
    mjsJoint* root = mjs_addFreeJoint(body(spec, "chassis"));
    set_name(root->element, "root");
    // Keep the joint at the chassis frame, which is the car's centre of mass.
    root->align = mjALIGNFREE_FALSE;
}

// The tank's gas as a point fixed to the chassis, weightless until `CarModel::set_gas`.
void add_gas(mjSpec& spec, const Vec3& centre_m) {
    mjsBody* gas = mjs_addBody(body(spec, "chassis"), nullptr);
    set_name(gas->element, "gas");
    const Vec3 centre = to_mujoco(centre_m);
    std::copy(centre.begin(), centre.end(), gas->pos);
    // Left unset, the compiler would offset the mass by `pos` a second time.
    std::fill_n(gas->ipos, 3, 0.0);
    gas->mass = 0.0;
    std::fill_n(gas->inertia, 3, 0.0);
    gas->explicitinertial = 1;
}

void set_tyre(mjSpec& spec, std::size_t wheel, float friction_slip,
              const ContactResponse& response) {
    const std::string link_name = wheel_part("wheel", wheel);
    const mjsBody* link = body(spec, link_name);
    mjsElement* element = mjs_firstChild(link, mjOBJ_GEOM, 0);
    for (; element != nullptr; element = mjs_nextChild(link, element, 0)) {
        mjsGeom* geom = mjs_asGeom(element);
        if (geom->contype == 0) {
            continue;
        }
        set_name(element, wheel_part("tyre", wheel));
        geom->condim = 3;
        geom->friction[0] = static_cast<double>(friction_slip);
        set_response(*geom, response);
        // The tyre's grip decides the contact, whatever the ground's friction.
        geom->priority = 1;
        return;
    }
    throw Error("car URDF: " + link_name + " has no collision cylinder");
}

// One actuator per thruster: its control is the push in newtons along the nozzle's +X.
void add_thruster(mjSpec& spec, std::size_t nozzle) {
    const std::string name(kNozzleNames[nozzle]);
    mjsSite* site = mjs_addSite(body(spec, name), nullptr);
    set_name(site->element, "thrust_" + name);
    mjsActuator* actuator = mjs_addActuator(&spec, nullptr);
    set_name(actuator->element, name);
    mjs_setToMotor(actuator);
    actuator->trntype = mjTRN_SITE;
    actuator->gear[0] = 1.0;
    mjs_setString(actuator->target, ("thrust_" + name).c_str());
}

// Spring, damper and bump stop as one clamped affine force, so MuJoCo steps the damping
// implicitly. The simulator sets the coefficients before every step.
void add_suspension(mjSpec& spec, std::size_t wheel, float max_force_n) {
    const std::string joint = wheel_part("suspension", wheel);
    require_joint(spec, joint);
    mjsActuator* actuator = mjs_addActuator(&spec, nullptr);
    set_name(actuator->element, joint);
    actuator->trntype = mjTRN_JOINT;
    mjs_setString(actuator->target, joint.c_str());
    actuator->gaintype = mjGAIN_FIXED;
    actuator->gainprm[0] = 0.0;
    actuator->biastype = mjBIAS_AFFINE;
    // The joint is positive in compression, so the suspension only ever pushes negative.
    actuator->forcelimited = mjLIMITED_TRUE;
    actuator->forcerange[0] = -static_cast<double>(max_force_n);
    actuator->forcerange[1] = 0.0;
}

// Holds a front knuckle at the wanted steering angle (set in eq_data while running).
void add_steering_hold(mjSpec& spec, std::size_t wheel) {
    const std::string joint = wheel_part("steering", wheel);
    require_joint(spec, joint);
    mjsEquality* hold = mjs_addEquality(&spec, nullptr);
    set_name(hold->element, joint);
    hold->type = mjEQ_JOINT;
    hold->objtype = mjOBJ_JOINT;
    // A time constant of two 1/120 s ticks, the stiffest MuJoCo keeps stable at that step.
    // Smaller steps keep it, so the hold does not change with the step.
    hold->solref[0] = 2.0 * static_cast<double>(kPhysicsDtS);
    mjs_setString(hold->name1, joint.c_str());
    for (double& coefficient : hold->data) {
        coefficient = 0.0;
    }
}

mjsSensor* add_sensor(mjSpec& spec, const std::string& name, mjtSensor type, mjtObj object_type,
                      const std::string& object) {
    mjsSensor* sensor = mjs_addSensor(&spec);
    set_name(sensor->element, name);
    sensor->type = type;
    sensor->objtype = object_type;
    mjs_setString(sensor->objname, object.c_str());
    return sensor;
}

void add_imu(mjSpec& spec) {
    mjsSite* imu = mjs_addSite(body(spec, "chassis"), nullptr);
    set_name(imu->element, "imu");
    add_sensor(spec, "accelerometer", mjSENS_ACCELEROMETER, mjOBJ_SITE, "imu");
    add_sensor(spec, "gyro", mjSENS_GYRO, mjOBJ_SITE, "imu");
    add_sensor(spec, "orientation", mjSENS_FRAMEQUAT, mjOBJ_SITE, "imu");
}

void add_wheel_sensors(mjSpec& spec, std::size_t wheel) {
    mjsSensor* contact = add_sensor(spec, wheel_part("contact", wheel), mjSENS_CONTACT,
                                    mjOBJ_GEOM, wheel_part("tyre", wheel));
    contact->reftype = mjOBJ_BODY;
    mjs_setString(contact->refname, "world");
    // Report only the number of contacts found between this tyre and anything fixed.
    contact->intprm[0] = 1 << mjCONDATA_FOUND;
    contact->intprm[1] = 0;
    contact->intprm[2] = 1;
    const std::string joint = wheel_part("suspension", wheel);
    add_sensor(spec, wheel_part("position", wheel), mjSENS_JOINTPOS, mjOBJ_JOINT, joint);
    add_sensor(spec, wheel_part("velocity", wheel), mjSENS_JOINTVEL, mjOBJ_JOINT, joint);
}

std::string save_xml(const mjSpec& spec) {
    std::array<char, kErrorSize> error{};
    std::vector<char> xml(1 << 16);
    while (true) {
        const int result = mj_saveXMLString(&spec, xml.data(), static_cast<int>(xml.size()),
                                            error.data(), kErrorSize);
        if (result == 0) {
            return std::string(xml.data());
        }
        // A positive result is the size the text needs.
        if (result < 0) {
            throw Error("MuJoCo could not write the scene: " + std::string(error.data()));
        }
        xml.resize(static_cast<std::size_t>(result) + 1);
    }
}

int id_of(const mjModel& model, mjtObj type, const std::string& name) {
    const int id = mj_name2id(&model, type, name.c_str());
    if (id < 0) {
        throw Error("the MuJoCo model lost \"" + name + "\"");
    }
    return id;
}

int joint_qpos(const mjModel& model, const std::string& joint) {
    return model.jnt_qposadr[id_of(model, mjOBJ_JOINT, joint)];
}

int joint_dof(const mjModel& model, const std::string& joint) {
    return model.jnt_dofadr[id_of(model, mjOBJ_JOINT, joint)];
}

int sensor_address(const mjModel& model, const std::string& sensor) {
    return model.sensor_adr[id_of(model, mjOBJ_SENSOR, sensor)];
}

WheelIds find_wheel(const mjModel& model, std::size_t wheel) {
    const std::string suspension = wheel_part("suspension", wheel);
    return {id_of(model, mjOBJ_BODY, wheel_part("wheel", wheel)),
            id_of(model, mjOBJ_GEOM, wheel_part("tyre", wheel)),
            joint_dof(model, wheel_part("spin", wheel)),
            joint_qpos(model, suspension),
            joint_dof(model, suspension),
            id_of(model, mjOBJ_ACTUATOR, suspension),
            sensor_address(model, wheel_part("contact", wheel)),
            sensor_address(model, wheel_part("position", wheel)),
            sensor_address(model, wheel_part("velocity", wheel))};
}

int find_roof(const mjModel& model, int chassis_body) {
    int roof = -1;
    for (int geom = 0; geom < model.ngeom; ++geom) {
        const bool collides = model.geom_bodyid[geom] == chassis_body && model.geom_contype[geom] != 0;
        if (collides && (roof < 0 || model.geom_pos[3 * geom + 2] > model.geom_pos[3 * roof + 2])) {
            roof = geom;
        }
    }
    if (roof < 0) {
        throw Error("the car URDF's chassis has no collision box");
    }
    return roof;
}

CarIds find_ids(const mjModel& model) {
    CarIds ids{};
    ids.chassis_body = id_of(model, mjOBJ_BODY, "chassis");
    ids.gas_body = mj_name2id(&model, mjOBJ_BODY, "gas");
    ids.ground_geom = id_of(model, mjOBJ_GEOM, "ground");
    ids.roof_geom = find_roof(model, ids.chassis_body);
    ids.root_qpos = joint_qpos(model, "root");
    ids.root_dof = joint_dof(model, "root");
    ids.accelerometer_sensor = sensor_address(model, "accelerometer");
    ids.gyro_sensor = sensor_address(model, "gyro");
    ids.orientation_sensor = sensor_address(model, "orientation");
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        ids.thruster_actuator[i] = id_of(model, mjOBJ_ACTUATOR, std::string(kNozzleNames[i]));
    }
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        ids.wheels[wheel] = find_wheel(model, wheel);
    }
    for (std::size_t wheel = 0; wheel < kSteeredWheelCount; ++wheel) {
        const std::string joint = wheel_part("steering", wheel);
        ids.steering_equality[wheel] = id_of(model, mjOBJ_EQUALITY, joint);
        ids.steering_qpos[wheel] = joint_qpos(model, joint);
    }
    return ids;
}

// What a point mass adds to the inertia about the origin (parallel-axis rule).
std::array<double, 9> point_inertia(double mass_kg, const Vec3& at) {
    const double square = at[0] * at[0] + at[1] * at[1] + at[2] * at[2];
    std::array<double, 9> inertia{};
    for (std::size_t row = 0; row < 3; ++row) {
        for (std::size_t column = 0; column < 3; ++column) {
            inertia[3 * row + column] =
                mass_kg * ((row == column ? square : 0.0) - at[row] * at[column]);
        }
    }
    return inertia;
}

// `share` of the way from `empty` to `full`, into `out`.
void blend(const std::vector<mjtNum>& empty, const std::vector<mjtNum>& full, double share,
           mjtNum* out) {
    for (std::size_t i = 0; i < empty.size(); ++i) {
        out[i] = std::lerp(empty[i], full[i], share);
    }
}

// The same between the reciprocals; a zero, as a fixed body's, stays zero.
void blend_reciprocals(const std::vector<mjtNum>& empty, const std::vector<mjtNum>& full,
                       double share, mjtNum* out) {
    for (std::size_t i = 0; i < empty.size(); ++i) {
        const bool zero = empty[i] == 0.0 || full[i] == 0.0;
        out[i] = zero ? empty[i] : 1.0 / std::lerp(1.0 / empty[i], 1.0 / full[i], share);
    }
}

// The car's bodies, without `skipped` (-1 for none).
MassProperties car_mass_properties(const mjModel& model, mjData& data, int chassis_body,
                                   int skipped) {
    mj_resetData(&model, &data);
    mj_kinematics(&model, &data);

    MassProperties total;
    std::array<double, 9> about_origin{};
    for (int body_id = 0; body_id < model.nbody; ++body_id) {
        if (model.body_rootid[body_id] != chassis_body || body_id == skipped) {
            continue;
        }
        const double mass_kg = model.body_mass[body_id];
        Vec3 at{};
        for (std::size_t k = 0; k < 3; ++k) {
            at[k] = data.xipos[3 * body_id + static_cast<int>(k)] -
                    data.xpos[3 * chassis_body + static_cast<int>(k)];
            total.centre_m[k] += mass_kg * at[k];
        }
        total.mass_kg += mass_kg;
        const mjtNum* axes = data.ximat + 9 * body_id;
        const mjtNum* principal = model.body_inertia + 3 * body_id;
        const std::array<double, 9> offset = point_inertia(mass_kg, at);
        for (std::size_t row = 0; row < 3; ++row) {
            for (std::size_t column = 0; column < 3; ++column) {
                for (std::size_t k = 0; k < 3; ++k) {
                    about_origin[3 * row + column] +=
                        axes[3 * row + k] * principal[k] * axes[3 * column + k];
                }
                about_origin[3 * row + column] += offset[3 * row + column];
            }
        }
    }
    for (double& axis : total.centre_m) {
        axis /= total.mass_kg;
    }
    const std::array<double, 9> shift = point_inertia(total.mass_kg, total.centre_m);
    for (std::size_t i = 0; i < 9; ++i) {
        total.inertia_kg_m2[i] = about_origin[i] - shift[i];
    }
    return total;
}

void require_drawn(bool passed, const char* problem) {
    if (!passed) {
        throw Error(std::string("drawn car: ") + problem);
    }
}

bool above_zero(float value) { return std::isfinite(value) && value > 0.0F; }

bool zero_or_more(float value) { return std::isfinite(value) && value >= 0.0F; }

void check_drawn_car(const DrawnCar& car) {
    require_drawn(above_zero(car.mass_kg), "mass_kg must be above zero");
    require_drawn(std::all_of(car.center_of_mass_m.begin(), car.center_of_mass_m.end(),
                              [](float value) { return std::isfinite(value); }),
                  "center_of_mass_m must be finite");
    require_drawn(std::all_of(car.inertia_kg_m2.begin(), car.inertia_kg_m2.end(), above_zero),
                  "inertia_kg_m2 must be above zero");
    require_drawn(std::all_of(car.max_force_n.begin(), car.max_force_n.end(), zero_or_more),
                  "max_force_n must be zero or more");
    require_drawn(above_zero(car.valve_time_constant_s),
                  "valve_time_constant_s must be above zero");
    require_drawn(above_zero(car.friction_slip), "friction_slip must be above zero");
    require_drawn(zero_or_more(car.ground_friction), "ground_friction must be zero or more");
    require_drawn(above_zero(car.thrust_scale), "thrust_scale must be above zero");
    require_drawn(above_zero(car.tank_capacity_kg), "tank_capacity_kg must be above zero");
}

// A body's inertial frame, as mjModel holds it.
struct Inertial {
    double mass_kg;
    Vec3 centre_m;
    std::array<double, 3> principal_kg_m2;
    std::array<double, 4> quat;
};

// What the chassis link must be for the whole car to be `car`.
Inertial chassis_inertial(const DrawnCar& car, const MassProperties& rest) {
    const double whole_kg = static_cast<double>(car.mass_kg);
    Inertial chassis{};
    chassis.mass_kg = whole_kg - rest.mass_kg;
    require_drawn(chassis.mass_kg > 0.0, "the wheels and hubs outweigh mass_kg");
    const Vec3 whole_centre =
        to_mujoco({car.center_of_mass_m[0], car.center_of_mass_m[1], car.center_of_mass_m[2]});
    for (std::size_t k = 0; k < 3; ++k) {
        chassis.centre_m[k] =
            (whole_kg * whole_centre[k] - rest.mass_kg * rest.centre_m[k]) / chassis.mass_kg;
    }
    // Every tensor about the chassis origin, then the chassis' moved to its own centre.
    const std::array<double, 9> whole_shift = point_inertia(whole_kg, whole_centre);
    const std::array<double, 9> rest_shift = point_inertia(rest.mass_kg, rest.centre_m);
    const std::array<double, 9> own_shift = point_inertia(chassis.mass_kg, chassis.centre_m);
    std::array<double, 9> tensor{};
    for (std::size_t i = 0; i < 9; ++i) {
        tensor[i] = whole_shift[i] - rest.inertia_kg_m2[i] - rest_shift[i] - own_shift[i];
    }
    // MuJoCo's x, y, z are roll, pitch and yaw.
    tensor[0] += static_cast<double>(car.inertia_kg_m2[0]);
    tensor[4] += static_cast<double>(car.inertia_kg_m2[2]);
    tensor[8] += static_cast<double>(car.inertia_kg_m2[1]);

    std::array<double, 9> axes{};
    mju_eig3(chassis.principal_kg_m2.data(), axes.data(), chassis.quat.data(), tensor.data());
    std::array<double, 3> sorted = chassis.principal_kg_m2;
    std::sort(sorted.begin(), sorted.end());
    require_drawn(sorted[0] > 0.0 && sorted[2] <= sorted[0] + sorted[1],
                  "the chassis would need an impossible inertia");
    return chassis;
}

}  // namespace

MassProperties with_point_mass(const MassProperties& body, double mass_kg, const Vec3& at_m) {
    MassProperties whole = body;
    whole.mass_kg += mass_kg;
    const double share = mass_kg / whole.mass_kg;
    Vec3 arm{};
    for (std::size_t k = 0; k < 3; ++k) {
        arm[k] = at_m[k] - body.centre_m[k];
        whole.centre_m[k] += share * arm[k];
    }
    // Two bodies about their shared centre: their reduced mass times the arm between them.
    const std::array<double, 9> spread = point_inertia(share * body.mass_kg, arm);
    for (std::size_t i = 0; i < 9; ++i) {
        whole.inertia_kg_m2[i] += spread[i];
    }
    return whole;
}

CarModel::CarModel(const std::string& urdf, const VehicleConfig& vehicle, double timestep_s,
                   const Scene& scene, const std::optional<Vec3>& gas_centre_m)
    : contact_(scene.contact) {
    SpecPtr spec = parse_urdf(urdf);
    set_options(*spec, timestep_s);
    spec->memory = static_cast<mjtSize>(kArenaBytes);
    set_collisions(*spec);
    if (contact_.speculative) {
        spec->option.enableflags |= mjENBL_SPECULATIVE;
    }
    set_body_contacts(*spec, contact_);
    add_ground(*spec, contact_);
    add_solids(*spec, scene.solids, "solid", contact_);
    add_free_joint(*spec);
    if (gas_centre_m) {
        add_gas(*spec, *gas_centre_m);
    }
    add_imu(*spec);
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        add_thruster(*spec, i);
    }
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        require_joint(*spec, wheel_part("spin", wheel));
        set_tyre(*spec, wheel, vehicle.wheels.friction_slip, contact_.tyre);
        add_suspension(*spec, wheel, vehicle.wheels.max_suspension_force_n);
        add_wheel_sensors(*spec, wheel);
    }
    for (std::size_t wheel = 0; wheel < kSteeredWheelCount; ++wheel) {
        add_steering_hold(*spec, wheel);
    }
    build(std::move(spec));
    base_ = world_;

    const DataPtr scratch(mj_makeData(model_.get()));
    if (!scratch) {
        throw Error("MuJoCo could not allocate the data to weigh the car");
    }
    rest_ = car_mass_properties(*model_, *scratch, ids_.chassis_body, ids_.chassis_body);
    const double mass_kg = model_->body_subtreemass[ids_.chassis_body];
    if (std::abs(mass_kg - static_cast<double>(vehicle.dry_mass_kg)) > kMassToleranceKg) {
        throw Error("the car URDF weighs " + std::to_string(mass_kg) +
                    " kg but vehicle.toml says " + std::to_string(vehicle.dry_mass_kg) +
                    "; regenerate it with `python -m ninelives.car_urdf`");
    }
}

CarModel::CarModel(const CarModel& other)
    : base_(other.base_), contact_(other.contact_), rest_(other.rest_) {
    use(other.world_);
}

CarModel CarModel::with_course(std::span<const Solid> course) const {
    CarModel next(*this);
    if (course.empty()) {
        next.use(base_);
        return next;
    }
    SpecPtr spec(mj_copySpec(base_.spec.get()));
    if (!spec) {
        throw Error("MuJoCo could not copy the car's spec");
    }
    add_solids(*spec, course, "course", contact_);
    next.build(std::move(spec));
    return next;
}

void CarModel::build(SpecPtr spec) {
    std::shared_ptr<const mjModel> compiled(mj_compile(spec.get(), nullptr), ModelDeleter{});
    if (!compiled) {
        throw Error("MuJoCo could not build the car: " + std::string(mjs_getError(spec.get())));
    }
    use({std::shared_ptr<const mjSpec>(spec.release(), SpecDeleter{}), std::move(compiled)});
}

void CarModel::use(World world) {
    ModelPtr model(mj_copyModel(nullptr, world.compiled.get()));
    if (!model) {
        throw Error("MuJoCo could not copy the car model");
    }
    ids_ = find_ids(*model);
    model_ = std::move(model);
    world_ = std::move(world);
}

std::string CarModel::scene_xml() const { return save_xml(*world_.spec); }

void CarModel::restore() { mj_copyModel(model_.get(), world_.compiled.get()); }

void CarModel::apply(const DrawnCar& car, mjData& scratch) {
    check_drawn_car(car);
    const Inertial chassis = chassis_inertial(car, rest_);
    restore();
    mjModel& model = *model_;
    const int body_id = ids_.chassis_body;
    model.body_mass[body_id] = chassis.mass_kg;
    std::copy(chassis.centre_m.begin(), chassis.centre_m.end(), model.body_ipos + 3 * body_id);
    std::copy(chassis.principal_kg_m2.begin(), chassis.principal_kg_m2.end(),
              model.body_inertia + 3 * body_id);
    std::copy(chassis.quat.begin(), chassis.quat.end(), model.body_iquat + 4 * body_id);
    // MuJoCo takes the larger friction of two geoms of equal priority, so the ground and
    // the body both need it. The tyres have priority, so theirs decides their contacts.
    for (int geom = 0; geom < model.ngeom; ++geom) {
        const bool body_box = model.geom_bodyid[geom] == body_id && model.geom_contype[geom] != 0;
        if (model.geom_bodyid[geom] == 0 || body_box) {
            model.geom_friction[3 * geom] = static_cast<double>(car.ground_friction);
        }
    }
    for (const WheelIds& wheel : ids_.wheels) {
        model.geom_friction[3 * wheel.tyre_geom] = static_cast<double>(car.friction_slip);
    }
    mj_setConst(&model, &scratch);
}

MassProperties CarModel::mass_properties(mjData& scratch) const {
    return car_mass_properties(*model_, scratch, ids_.chassis_body, ids_.gas_body);
}

void CarModel::weigh_gas(double full_kg, mjData& scratch) {
    full_gas_kg_ = full_kg;
    read_constants(0.0, scratch, empty_tank_);
    read_constants(full_kg, scratch, full_tank_);
}

void CarModel::read_constants(double gas_kg, mjData& scratch, GasConstants& constants) {
    mjModel& model = *model_;
    model.body_mass[ids_.gas_body] = gas_kg;
    mj_setConst(&model, &scratch);
    constants.body_subtreemass.assign(model.body_subtreemass,
                                      model.body_subtreemass + model.nbody);
    constants.body_invweight0.assign(model.body_invweight0,
                                     model.body_invweight0 + 2 * model.nbody);
    constants.dof_invweight0.assign(model.dof_invweight0, model.dof_invweight0 + model.nv);
    constants.dof_M0.assign(model.dof_M0, model.dof_M0 + model.nv);
    constants.meaninertia = model.stat.meaninertia;
    constants.meanmass = model.stat.meanmass;
}

// Masses and inertias grow in a straight line with the gas. The inverse weights are close
// to one over a mass, so their reciprocals do: tests/test_pressure_air.cpp holds them to
// 0.2 % of `mj_setConst`.
void CarModel::set_gas(double gas_kg) {
    mjModel& model = *model_;
    const double share = gas_kg / full_gas_kg_;
    model.body_mass[ids_.gas_body] = gas_kg;
    blend(empty_tank_.body_subtreemass, full_tank_.body_subtreemass, share,
          model.body_subtreemass);
    blend(empty_tank_.dof_M0, full_tank_.dof_M0, share, model.dof_M0);
    blend_reciprocals(empty_tank_.body_invweight0, full_tank_.body_invweight0, share,
                      model.body_invweight0);
    blend_reciprocals(empty_tank_.dof_invweight0, full_tank_.dof_invweight0, share,
                      model.dof_invweight0);
    model.stat.meaninertia = std::lerp(empty_tank_.meaninertia, full_tank_.meaninertia, share);
    model.stat.meanmass = std::lerp(empty_tank_.meanmass, full_tank_.meanmass, share);
}

}  // namespace ninelives

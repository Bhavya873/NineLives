// Builds the MuJoCo model: the URDF, then everything the URDF cannot say, added through
// mjSpec before compiling.
#include "ninelives/car_model.hpp"

#include <algorithm>
#include <cmath>
#include <string_view>
#include <variant>
#include <vector>

#include "ninelives/error.hpp"
#include "ninelives/real_air.hpp"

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

mjsBody& body(mjSpec& spec, const std::string& name) {
    mjsBody* found = mjs_findBody(&spec, name.c_str());
    if (found == nullptr) {
        throw Error("car URDF has no link \"" + name + "\"");
    }
    return *found;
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
    mjsGeom* ground = mjs_addGeom(&body(spec, "world"), nullptr);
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

void add_solids(mjSpec& spec, const Scene& scene) {
    for (std::size_t i = 0; i < scene.solids.size(); ++i) {
        const std::string name = "solid_" + std::to_string(i);
        mjsGeom* geom = mjs_addGeom(&body(spec, "world"), nullptr);
        set_name(geom->element, name);
        make_fixed(*geom, scene.contact);
        geom->margin = scene.contact.early_margin_m;
        std::visit([&](const auto& solid) { shape_geom(spec, *geom, solid, name); },
                   scene.solids[i]);
    }
}

void set_body_contacts(mjSpec& spec, const ContactSettings& contact) {
    const mjsBody& chassis = body(spec, "chassis");
    for (mjsElement* element = mjs_firstChild(&chassis, mjOBJ_GEOM, 0); element != nullptr;
         element = mjs_nextChild(&chassis, element, 0)) {
        mjsGeom* geom = mjs_asGeom(element);
        if (geom->contype != 0) {
            set_body_contact(*geom, contact);
        }
    }
}

void add_free_joint(mjSpec& spec) {
    mjsJoint* root = mjs_addFreeJoint(&body(spec, "chassis"));
    set_name(root->element, "root");
    // Keep the joint at the chassis frame, which is the car's centre of mass.
    root->align = mjALIGNFREE_FALSE;
}

void set_tyre(mjSpec& spec, std::size_t wheel, float friction_slip,
              const ContactResponse& response) {
    // Named: GCC takes a reference returned for a temporary string to be dangling.
    const std::string link_name = wheel_part("wheel", wheel);
    const mjsBody& link = body(spec, link_name);
    mjsElement* element = mjs_firstChild(&link, mjOBJ_GEOM, 0);
    for (; element != nullptr; element = mjs_nextChild(&link, element, 0)) {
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
    mjsSite* site = mjs_addSite(&body(spec, name), nullptr);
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

mjsSensor& add_sensor(mjSpec& spec, const std::string& name, mjtSensor type, mjtObj object_type,
                      const std::string& object) {
    mjsSensor* sensor = mjs_addSensor(&spec);
    set_name(sensor->element, name);
    sensor->type = type;
    sensor->objtype = object_type;
    mjs_setString(sensor->objname, object.c_str());
    return *sensor;
}

void add_imu(mjSpec& spec) {
    mjsSite* imu = mjs_addSite(&body(spec, "chassis"), nullptr);
    set_name(imu->element, "imu");
    add_sensor(spec, "accelerometer", mjSENS_ACCELEROMETER, mjOBJ_SITE, "imu");
    add_sensor(spec, "gyro", mjSENS_GYRO, mjOBJ_SITE, "imu");
    add_sensor(spec, "orientation", mjSENS_FRAMEQUAT, mjOBJ_SITE, "imu");
}

void add_wheel_sensors(mjSpec& spec, std::size_t wheel) {
    mjsSensor& contact = add_sensor(spec, wheel_part("contact", wheel), mjSENS_CONTACT,
                                    mjOBJ_GEOM, wheel_part("tyre", wheel));
    contact.reftype = mjOBJ_BODY;
    mjs_setString(contact.refname, "world");
    // Report only the number of contacts found between this tyre and anything fixed.
    contact.intprm[0] = 1 << mjCONDATA_FOUND;
    contact.intprm[1] = 0;
    contact.intprm[2] = 1;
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

}  // namespace

CarModel::CarModel(const std::string& urdf, const VehicleConfig& vehicle, double timestep_s,
                   const Scene& scene) {
    const SpecPtr spec = parse_urdf(urdf);
    set_options(*spec, timestep_s);
    spec->memory = static_cast<mjtSize>(kArenaBytes);
    set_collisions(*spec);
    if (scene.contact.speculative) {
        spec->option.enableflags |= mjENBL_SPECULATIVE;
    }
    set_body_contacts(*spec, scene.contact);
    add_ground(*spec, scene.contact);
    add_solids(*spec, scene);
    add_free_joint(*spec);
    add_imu(*spec);
    if (real_air().adds_mass()) {
        mjsBody* air = mjs_addBody(mjs_findBody(spec.get(), "chassis"), nullptr);
        set_name(air->element, "air");
        air->mass = 1.0;
        air->explicitinertial = 1;
        // Per kg: a solid 1.2 m long, 1.0 m wide, 0.6 m high, at the car's centre of mass.
        air->inertia[0] = (1.0 + 0.36) / 12.0;
        air->inertia[1] = (1.44 + 0.36) / 12.0;
        air->inertia[2] = (1.44 + 1.0) / 12.0;
    }
    for (std::size_t i = 0; i < kNozzleCount; ++i) {
        add_thruster(*spec, i);
    }
    for (std::size_t wheel = 0; wheel < kWheelCount; ++wheel) {
        require_joint(*spec, wheel_part("spin", wheel));
        set_tyre(*spec, wheel, vehicle.wheels.friction_slip, scene.contact.tyre);
        add_suspension(*spec, wheel, vehicle.wheels.max_suspension_force_n);
        add_wheel_sensors(*spec, wheel);
    }
    for (std::size_t wheel = 0; wheel < kSteeredWheelCount; ++wheel) {
        add_steering_hold(*spec, wheel);
    }

    model_.reset(mj_compile(spec.get(), nullptr));
    if (!model_) {
        throw Error("MuJoCo could not build the car: " + std::string(mjs_getError(spec.get())));
    }
    ids_ = find_ids(*model_);
    scene_xml_ = save_xml(*spec);

    double mass_kg = model_->body_subtreemass[ids_.chassis_body];
    if (real_air().adds_mass()) {
        mass_kg -= 1.0;
    }
    if (std::abs(mass_kg - static_cast<double>(vehicle.dry_mass_kg)) > kMassToleranceKg) {
        throw Error("the car URDF weighs " + std::to_string(mass_kg) +
                    " kg but vehicle.toml says " + std::to_string(vehicle.dry_mass_kg) +
                    "; regenerate it with `python -m ninelives.car_urdf`");
    }
}

CarModel::CarModel(const CarModel& other)
    : model_(mj_copyModel(nullptr, other.model_.get())),
      ids_(other.ids_),
      scene_xml_(other.scene_xml_) {
    if (!model_) {
        throw Error("MuJoCo could not copy the car model");
    }
}

}  // namespace ninelives

//! What Rapier says about the car: the ground under it, and its mass and nozzle pushes.

use rapier3d::prelude::*;

use crate::car::Car;
use nl_rules::car_state::{
    CarModel, MAX_HEIGHT_M, TERRAIN_PROBE_CAP_M, TERRAIN_PROBE_COUNT, TERRAIN_PROBE_DISTANCES_M,
    WRENCH_SIZE,
};
use nl_rules::conventions::NOZZLE_COUNT;
use nl_rules::thrusters::nozzle_force_and_torque_at_full_throttle;

/// SPEC §9.2: a world-down ray from the centre of mass, ignoring the car itself.
pub(crate) fn height_above_ground_m(physics: &PhysicsWorld, car: &Car) -> f32 {
    let centre = physics.bodies[car.chassis].translation();
    distance_down_m(physics, car, centre, MAX_HEIGHT_M).unwrap_or(MAX_HEIGHT_M)
}

/// How far straight down from `start` the nearest thing other than the car is, looking
/// at most `max_m`; None if nothing is that close. The height and the terrain probes
/// both use it, so they always see the world the same way.
fn distance_down_m(physics: &PhysicsWorld, car: &Car, start: Vector, max_m: f32) -> Option<f32> {
    let ray = Ray::new(start, Vector::new(0.0, -1.0, 0.0));
    let filter = QueryFilter::default().exclude_rigid_body(car.chassis);
    physics
        .cast_ray(&ray, max_m, true, filter)
        .map(|(_, distance_m)| distance_m)
}

/// SPEC §9.2 rows 26–30: the ground height relative to the centre of mass at each of
/// `TERRAIN_PROBE_DISTANCES_M` ahead along the car's horizontal heading, capped to
/// ±`TERRAIN_PROBE_CAP_M`. Each probe is a world-down ray starting the cap above the
/// centre of mass, so a ramp or wall taller than the car shows up as a positive height.
/// A probe that finds nothing reads minus the cap (a drop deeper than the cap).
pub(crate) fn terrain_probe_heights_m(
    physics: &PhysicsWorld,
    car: &Car,
) -> [f32; TERRAIN_PROBE_COUNT] {
    let cap_m = TERRAIN_PROBE_CAP_M;
    let body = &physics.bodies[car.chassis];
    let centre = body.translation();
    let heading = horizontal_heading(body.rotation());
    let mut heights_m = [-cap_m; TERRAIN_PROBE_COUNT];
    for (index, distance_m) in TERRAIN_PROBE_DISTANCES_M.iter().enumerate() {
        let start = centre + heading * *distance_m + Vector::new(0.0, cap_m, 0.0);
        if let Some(hit_distance_m) = distance_down_m(physics, car, start, 2.0 * cap_m) {
            heights_m[index] = cap_m - hit_distance_m;
        }
    }
    heights_m
}

/// The car's nose direction flattened onto the ground plane, as a unit vector. When the
/// nose points almost straight up or down there is no clear heading, so world +X is used.
fn horizontal_heading(rotation: &Rotation) -> Vector {
    let nose = *rotation * Vector::X;
    let flat = Vector::new(nose.x, 0.0, nose.z);
    if flat.length() < 1e-3 {
        return Vector::X;
    }
    flat.normalize()
}

/// Reads the car's mass, inertia and nozzle pushes.
pub(crate) fn read_car_model(physics: &PhysicsWorld, car: &Car) -> CarModel {
    let body = &physics.bodies[car.chassis];
    let mass_properties = &body.mass_properties().local_mprops;
    // The body axes are the principal axes, but `principal_inertia()` lists the moments
    // in Rapier's own axis order (it swapped yaw and pitch), so read the body-frame
    // inertia matrix's diagonal instead.
    let inertia = mass_properties.reconstruct_inertia_matrix();
    let inertia_body_kg_m2 = [inertia.x_axis.x, inertia.y_axis.y, inertia.z_axis.z];
    let centre_of_mass_m = mass_properties.local_com;
    let mut nozzle_wrenches = [[0.0; WRENCH_SIZE]; NOZZLE_COUNT];
    for (index, nozzle) in car.config().thrusters.nozzles.iter().enumerate() {
        let (force_n, _) = nozzle_force_and_torque_at_full_throttle(nozzle);
        // Rapier turns a push into torque about the true centre of mass.
        let lever_m = Vector::from_array(nozzle.position_m) - centre_of_mass_m;
        let torque_n_m = lever_m.cross(force_n);
        let [fx, fy, fz] = force_n.to_array();
        let [tx, ty, tz] = torque_n_m.to_array();
        nozzle_wrenches[index] = [fx, fy, fz, tx, ty, tz];
    }
    CarModel {
        mass_kg: body.mass(),
        principal_inertia_kg_m2: inertia_body_kg_m2,
        nozzle_wrenches,
        exhaust_speed_m_s: car.exhaust_speed_m_s(),
    }
}

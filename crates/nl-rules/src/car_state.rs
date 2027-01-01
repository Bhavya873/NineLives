//! What a controller can know about the car (SPEC §8, §9.2).
//!
//! `CarState` is the car's physical state on one control step, shaped like the physical
//! rows of the M5 observation (`ObsSpec` will scale and pack these same values) plus the
//! tank gate the allocation needs. `CarModel` is what does not change during a run: mass,
//! inertia and what each nozzle can push.

use crate::chassis_mass::as_rapier_stores;
use crate::conventions::{NOZZLE_COUNT, ON_WHEELS_MIN_WHEELS, WHEEL_COUNT};
use crate::ground::Ground;
use crate::math::{Rotation, Vector};
use crate::thrusters::nozzle_force_and_torque_at_full_throttle;
use crate::vehicle_config::{ThrusterConfig, VehicleConfig};

/// Longest downward ray for `CarState::height_m` (SPEC §9.2: capped at 20 m).
pub const MAX_HEIGHT_M: f32 = 20.0;
/// Number of terrain probes (SPEC §9.2 rows 26–30).
pub const TERRAIN_PROBE_COUNT: usize = 5;
/// How far ahead the terrain probes look, along the car's horizontal heading, in m.
pub const TERRAIN_PROBE_DISTANCES_M: [f32; TERRAIN_PROBE_COUNT] = [2.0, 4.0, 6.0, 8.0, 10.0];
/// Terrain probe heights are capped to ±this, in m (the same cap as the height).
pub const TERRAIN_PROBE_CAP_M: f32 = MAX_HEIGHT_M;
/// Rows of a wrench: force x, y, z then torque x, y, z (body frame).
pub const WRENCH_SIZE: usize = 6;
/// The first `FORCE_ROWS` rows of a wrench are force; the rest are torque.
pub const FORCE_ROWS: usize = 3;

/// A force and torque on the car: [force x, y, z, torque x, y, z] in the body frame.
pub type Wrench = [f32; WRENCH_SIZE];

/// The car's state on one control step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CarState {
    /// Unit vector of world-down in the body frame (+X forward, +Y up, +Z right).
    pub gravity_dir_body: [f32; 3],
    /// Angular velocity in the body frame: roll rate about +X, yaw about +Y, pitch about +Z.
    pub angular_velocity_body_rad_s: [f32; 3],
    /// Velocity of the centre of mass in the body frame.
    pub linear_velocity_body_m_s: [f32; 3],
    /// Distance straight down from the centre of mass to whatever is below it,
    /// capped at `MAX_HEIGHT_M`.
    pub height_m: f32,
    /// Which wheels touch the ground, in wheel order FL, FR, RL, RR.
    pub wheel_contact: [bool; WHEEL_COUNT],
    /// The mode's thrust relative to the Realistic baseline (SPEC §9.2 row 19).
    pub mode_thrust_scale: f32,
    /// How much of its thrust the tank still allows (SPEC §7.5): 0..1, and a little above
    /// 1 high up with the pressure air model.
    pub tank_gate: f32,
}

impl CarState {
    /// How many wheels touch the ground.
    pub fn wheels_down(&self) -> usize {
        self.wheel_contact.iter().filter(|down| **down).count()
    }

    /// True when the car is driving on its wheels (the same rule Hop and refill use).
    pub fn on_wheels(&self) -> bool {
        self.wheels_down() >= ON_WHEELS_MIN_WHEELS
    }

    /// How much the car's up axis points along world up: 1 upright, 0 on its side,
    /// -1 upside down.
    pub fn up_alignment(&self) -> f32 {
        -self.gravity_dir_body[1]
    }

    /// Size of the angular velocity, in rad/s.
    pub fn spin_rad_s(&self) -> f32 {
        let [x, y, z] = self.angular_velocity_body_rad_s;
        (x * x + y * y + z * z).sqrt()
    }

    /// How fast the car falls (positive downward), in m/s.
    pub fn falling_speed_m_s(&self) -> f32 {
        let [gx, gy, gz] = self.gravity_dir_body;
        let [vx, vy, vz] = self.linear_velocity_body_m_s;
        gx * vx + gy * vy + gz * vz
    }
}

/// How the car was moving just before it touched down.
#[derive(Debug, Clone, Copy, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct Touchdown {
    /// Spin size, in rad/s.
    pub spin_rad_s: f32,
    /// Fall speed (positive downward), in m/s.
    pub fall_m_s: f32,
}

impl Touchdown {
    /// The motion of `state` (the car on the step before it touched).
    pub fn of(state: &CarState) -> Touchdown {
        Touchdown {
            spin_rad_s: state.spin_rad_s(),
            fall_m_s: state.falling_speed_m_s(),
        }
    }
}

impl Default for CarState {
    /// A car at rest on its wheels: what tests and the Off controller can assume.
    fn default() -> CarState {
        CarState {
            gravity_dir_body: [0.0, -1.0, 0.0],
            angular_velocity_body_rad_s: [0.0; 3],
            linear_velocity_body_m_s: [0.0; 3],
            height_m: 0.6,
            wheel_contact: [true; WHEEL_COUNT],
            mode_thrust_scale: 1.0,
            tank_gate: 1.0,
        }
    }
}

/// What the car is, for controllers that plan forces (PD's allocation, SPEC §8).
#[derive(Debug, Clone, PartialEq)]
pub struct CarModel {
    pub mass_kg: f32,
    /// Principal moments of inertia about the body axes X, Y, Z.
    pub principal_inertia_kg_m2: [f32; 3],
    /// Each nozzle's push at full throttle in Realistic mode: the columns of the
    /// SPEC's 6×10 matrix `B`.
    pub nozzle_wrenches: [Wrench; NOZZLE_COUNT],
    /// How fast the air leaves a nozzle, in m/s: air used per second = push / this.
    pub exhaust_speed_m_s: f32,
}

impl CarModel {
    /// The model of the car `vehicle` describes, bit for bit what a Rapier world holding
    /// it reports (`chassis_mass`).
    pub fn from_config(vehicle: &VehicleConfig) -> CarModel {
        let stored = as_rapier_stores(&vehicle.chassis);
        CarModel {
            mass_kg: stored.mass_kg,
            principal_inertia_kg_m2: stored.inertia_kg_m2,
            nozzle_wrenches: nozzle_wrenches(&vehicle.thrusters, stored.centre_of_mass_m),
            exhaust_speed_m_s: vehicle.thrusters.exhaust_speed_m_s,
        }
    }
}

/// Each nozzle's push and twist at full throttle in Realistic mode, about the centre of
/// mass at `centre_of_mass_m` (body frame).
pub fn nozzle_wrenches(
    thrusters: &ThrusterConfig,
    centre_of_mass_m: Vector,
) -> [Wrench; NOZZLE_COUNT] {
    let mut wrenches = [[0.0; WRENCH_SIZE]; NOZZLE_COUNT];
    for (wrench, nozzle) in wrenches.iter_mut().zip(&thrusters.nozzles) {
        let (force_n, _) = nozzle_force_and_torque_at_full_throttle(nozzle);
        // Rapier turns a push into torque about the true centre of mass.
        let lever_m = Vector::from_array(nozzle.position_m) - centre_of_mass_m;
        let torque_n_m = lever_m.cross(force_n);
        let [fx, fy, fz] = force_n.to_array();
        let [tx, ty, tz] = torque_n_m.to_array();
        *wrench = [fx, fy, fz, tx, ty, tz];
    }
    wrenches
}

/// SPEC §9.2: a world-down ray from the centre of mass.
pub fn height_above_ground_m(ground: &impl Ground, centre_m: Vector) -> f32 {
    ground
        .distance_down_m(centre_m, MAX_HEIGHT_M)
        .unwrap_or(MAX_HEIGHT_M)
}

/// SPEC §9.2 rows 26–30: the ground height relative to the centre of mass at each of
/// `TERRAIN_PROBE_DISTANCES_M` ahead along the car's horizontal heading, capped to
/// ±`TERRAIN_PROBE_CAP_M`. Each probe is a world-down ray starting the cap above the
/// centre of mass, so a ramp or wall taller than the car shows up as a positive height.
/// A probe that finds nothing reads minus the cap (a drop deeper than the cap).
pub fn terrain_probe_heights_m(
    ground: &impl Ground,
    centre_m: Vector,
    rotation: Rotation,
) -> [f32; TERRAIN_PROBE_COUNT] {
    let cap_m = TERRAIN_PROBE_CAP_M;
    let heading = horizontal_heading(rotation);
    let mut heights_m = [-cap_m; TERRAIN_PROBE_COUNT];
    for (index, distance_m) in TERRAIN_PROBE_DISTANCES_M.iter().enumerate() {
        let start = centre_m + heading * *distance_m + Vector::new(0.0, cap_m, 0.0);
        if let Some(hit_distance_m) = ground.distance_down_m(start, 2.0 * cap_m) {
            heights_m[index] = cap_m - hit_distance_m;
        }
    }
    heights_m
}

/// The car's nose direction flattened onto the ground plane, as a unit vector. When the
/// nose points almost straight up or down there is no clear heading, so world +X is used.
fn horizontal_heading(rotation: Rotation) -> Vector {
    let nose = rotation * Vector::X;
    let flat = Vector::new(nose.x, 0.0, nose.z);
    if flat.length() < 1e-3 {
        return Vector::X;
    }
    flat.normalize()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ground::testing::Ledge;

    #[test]
    fn the_height_is_the_distance_down_and_no_more_than_the_cap() {
        let ground = Ledge { edge_x_m: 0.0 };

        let low = height_above_ground_m(&ground, Vector::new(0.0, 3.0, 0.0));
        let high = height_above_ground_m(&ground, Vector::new(0.0, 500.0, 0.0));
        let over_nothing = height_above_ground_m(&ground, Vector::new(1.0, 3.0, 0.0));

        assert_eq!(low, 3.0);
        assert_eq!(high, MAX_HEIGHT_M);
        assert_eq!(over_nothing, MAX_HEIGHT_M);
    }

    #[test]
    fn a_probe_past_the_edge_reads_the_deepest_drop() {
        let ground = Ledge { edge_x_m: 5.0 };

        let heights_m =
            terrain_probe_heights_m(&ground, Vector::new(0.0, 2.0, 0.0), Rotation::IDENTITY);

        let drop = -TERRAIN_PROBE_CAP_M;
        assert_eq!(heights_m, [-2.0, -2.0, drop, drop, drop]);
    }
}

//! Running the world's rules on a car that another engine moved (the MuJoCo batch in
//! `cpp/`, ADR-004). `World::begin_external_step` does what `step` does before the
//! physics, the caller steps its own engine with the returned `PhysicsCommand`, and
//! `World::finish_external_step` takes that engine's state as a `PhysicsSample` and
//! applies the same rules as after a Rapier step.
//!
//! Rapier never steps such a world. It still holds the car's pose and the course for the
//! ground queries (height, terrain probes, landing view), so removing Rapier must
//! replace those queries. A kick plate's push goes to the other engine with the next
//! step's command, and so does a Chaos knock or a shove (`outside_forces`) on its own
//! step. The other engine blows the wind itself, from the level and direction set here
//! (`World::wind_level`).

use rapier3d::prelude::*;

use crate::car::ExternalWheels;
use crate::contacts::{BodyPose, MotionBeforeStep, sampled_body_contacts};
use crate::conventions::{NOZZLE_COUNT, WHEEL_COUNT};
#[cfg(test)]
use crate::diagnostics::ChassisPart;
use crate::input::InputFrame;

use super::World;

/// Most body and roof contact points one sample can hold.
pub const MAX_BODY_CONTACTS: usize = 32;

/// Numbers per contact point in a row: position, distance, roof flag, normal, solid flag.
const CONTACT_WIDTH: usize = 9;

/// The layout of a command as a row of `f32`: each field's name and width, in order.
/// `cpp/` declares the same list, and Python compares the two.
pub const COMMAND_FIELDS: [(&str, usize); 5] = [
    ("throttles", NOZZLE_COUNT),
    ("pedal", 1),
    ("steer", 1),
    ("push_n_s", 3),
    ("angular_push_n_m_s", 3),
];

/// How many numbers a command row holds.
pub const COMMAND_LEN: usize = NOZZLE_COUNT + 8;

/// A one-off push on the car (a kick plate's, a Chaos knock or a shove), in the world
/// frame unless said otherwise.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Push {
    /// Change of momentum, in N·s.
    pub impulse_n_s: [f32; 3],
    /// Change of angular momentum about the centre of mass, in N·m·s.
    pub angular_n_m_s: [f32; 3],
}

impl Push {
    /// This push, given in the body frame, in the world frame of a car turned by
    /// `rotation_xyzw`.
    pub(crate) fn turned(self, rotation_xyzw: [f32; 4]) -> Push {
        let [x, y, z, w] = rotation_xyzw;
        let rotation = Rotation::from_xyzw(x, y, z, w);
        let turn = |v: [f32; 3]| (rotation * Vector::from_array(v)).to_array();
        Push {
            impulse_n_s: turn(self.impulse_n_s),
            angular_n_m_s: turn(self.angular_n_m_s),
        }
    }

    /// Both pushes at once.
    pub(crate) fn add(&mut self, other: Push) {
        for axis in 0..3 {
            self.impulse_n_s[axis] += other.impulse_n_s[axis];
            self.angular_n_m_s[axis] += other.angular_n_m_s[axis];
        }
    }
}

/// What the other engine must apply on one physics step.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct PhysicsCommand {
    /// What the valves are told, with the thruster interlock applied.
    pub throttles: [f32; NOZZLE_COUNT],
    /// The driver's pedal, -1..1: forward, or brake then reverse.
    pub pedal: f32,
    /// The driver's steering, -1..1: positive turns left.
    pub steer: f32,
    /// Applied once, before the step.
    pub push: Push,
}

impl PhysicsCommand {
    /// The command laid out as `COMMAND_FIELDS`.
    pub fn to_row(&self) -> [f32; COMMAND_LEN] {
        let mut values = self
            .throttles
            .into_iter()
            .chain([self.pedal, self.steer])
            .chain(self.push.impulse_n_s)
            .chain(self.push.angular_n_m_s);
        std::array::from_fn(|_| values.next().unwrap_or_default())
    }
}

/// The layout of a sample as a row of `f32`: each field's name and width, in order.
/// `cpp/` declares the same list, and Python compares the two.
pub const ROW_FIELDS: [(&str, usize); 14] = [
    ("position_m", 3),
    ("rotation_xyzw", 4),
    ("linear_velocity_m_s", 3),
    ("angular_velocity_rad_s", 3),
    ("linear_velocity_before_step_m_s", 3),
    ("angular_velocity_before_step_rad_s", 3),
    ("wheel_contact", WHEEL_COUNT),
    ("suspension_m", WHEEL_COUNT),
    ("valve_openings", NOZZLE_COUNT),
    ("air_kg", 1),
    ("air_used_kg", 1),
    ("tank_idle_s", 1),
    ("contact_count", 1),
    ("contacts", MAX_BODY_CONTACTS * CONTACT_WIDTH),
];

/// How many numbers a row holds.
pub const ROW_LEN: usize = row_len();

const fn row_len() -> usize {
    let mut total = 0;
    let mut field = 0;
    while field < ROW_FIELDS.len() {
        total += ROW_FIELDS[field].1;
        field += 1;
    }
    total
}

/// A point where the body or roof box touches the ground or a course shape.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct ContactPoint {
    /// World position.
    pub position_m: [f32; 3],
    /// Gap between the surfaces; negative when they overlap.
    pub distance_m: f32,
    /// The point is on the roof box, not the body.
    pub roof: bool,
    /// The surface's normal there, pointing from the car into it (unit, world frame).
    pub normal: [f32; 3],
    /// The point is on a course solid, not the ground.
    pub solid: bool,
}

/// The car after one physics step of an external engine, in the repo's axes.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct PhysicsSample {
    /// The chassis frame's position, world frame.
    pub position_m: [f32; 3],
    /// Unit quaternion (x, y, z, w).
    pub rotation_xyzw: [f32; 4],
    /// The centre of mass's, world frame.
    pub linear_velocity_m_s: [f32; 3],
    /// World frame.
    pub angular_velocity_rad_s: [f32; 3],
    /// The velocity the physics step started from, world frame: impact and landing speeds
    /// are judged on it, because the step's contacts have already slowed the car.
    pub linear_velocity_before_step_m_s: [f32; 3],
    /// World frame.
    pub angular_velocity_before_step_rad_s: [f32; 3],
    /// Which wheels touch the ground, FL, FR, RL, RR.
    pub wheel_contact: [bool; WHEEL_COUNT],
    /// How far each spring is pushed in from its rest length, in m.
    pub suspension_m: [f32; WHEEL_COUNT],
    /// How open each thruster valve is, 0..1.
    pub valve_openings: [f32; NOZZLE_COUNT],
    /// Air left in the tank.
    pub air_kg: f32,
    /// All the air used since the tank was filled.
    pub air_used_kg: f32,
    /// Seconds since air was last used.
    pub tank_idle_s: f32,
    /// The first `contact_count` of `contacts` are real.
    pub contact_count: usize,
    /// Body and roof contact points.
    pub contacts: [ContactPoint; MAX_BODY_CONTACTS],
}

/// Why a row could not be read.
#[derive(Debug, PartialEq, Eq, thiserror::Error)]
pub enum SampleError {
    #[error("a physics row needs {ROW_LEN} numbers, not {0}")]
    WrongLength(usize),

    #[error("a physics row holds a NaN or infinite number at index {0}")]
    NotFinite(usize),

    #[error("a physics row has a contact count outside 0 to {MAX_BODY_CONTACTS}")]
    BadContactCount,
}

impl PhysicsSample {
    /// Reads a row laid out as `ROW_FIELDS`. Flags are 0 or 1.
    pub fn from_row(row: &[f32]) -> Result<PhysicsSample, SampleError> {
        if row.len() != ROW_LEN {
            return Err(SampleError::WrongLength(row.len()));
        }
        if let Some(index) = row.iter().position(|value| !value.is_finite()) {
            return Err(SampleError::NotFinite(index));
        }
        let mut values = row.iter().copied();
        let mut sample = PhysicsSample {
            position_m: take(&mut values),
            rotation_xyzw: take(&mut values),
            linear_velocity_m_s: take(&mut values),
            angular_velocity_rad_s: take(&mut values),
            linear_velocity_before_step_m_s: take(&mut values),
            angular_velocity_before_step_rad_s: take(&mut values),
            wheel_contact: take::<WHEEL_COUNT>(&mut values).map(|flag| flag != 0.0),
            suspension_m: take(&mut values),
            valve_openings: take(&mut values),
            ..PhysicsSample::default()
        };
        let [air_kg, air_used_kg, tank_idle_s, count] = take(&mut values);
        if !(0.0..=MAX_BODY_CONTACTS as f32).contains(&count) || count.fract() != 0.0 {
            return Err(SampleError::BadContactCount);
        }
        sample.air_kg = air_kg;
        sample.air_used_kg = air_used_kg;
        sample.tank_idle_s = tank_idle_s;
        sample.contact_count = count as usize;
        for contact in &mut sample.contacts {
            let [x, y, z, distance_m, roof, nx, ny, nz, solid] = take::<CONTACT_WIDTH>(&mut values);
            *contact = ContactPoint {
                position_m: [x, y, z],
                distance_m,
                roof: roof != 0.0,
                normal: [nx, ny, nz],
                solid: solid != 0.0,
            };
        }
        Ok(sample)
    }

    fn contacts(&self) -> &[ContactPoint] {
        &self.contacts[..self.contact_count.min(MAX_BODY_CONTACTS)]
    }
}

/// The next `N` values; zeros past the end, which `from_row`'s length check rules out.
fn take<const N: usize>(values: &mut impl Iterator<Item = f32>) -> [f32; N] {
    std::array::from_fn(|_| values.next().unwrap_or_default())
}

impl World {
    /// Everything `step` does before the physics: reads `input` and returns what the other
    /// engine applies this step, with this step's knock and the push of a kick plate
    /// crossed on the last one. The caller must not use this on a crashed car.
    pub fn begin_external_step(&mut self, input: InputFrame) -> PhysicsCommand {
        let presses = input.newly_pressed_buttons(self.previous_input);
        self.previous_input = input;
        let knock = self.apply_driver_input(input, presses);
        let mut push = std::mem::take(&mut self.pending_push);
        push.add(knock);
        PhysicsCommand {
            throttles: self.commanded_throttles(),
            pedal: input.throttle_fraction(),
            steer: input.steer_fraction(),
            push,
        }
    }

    /// Takes the state the external engine reached and applies the rules of `step` that
    /// follow the physics. Returns the closing speed the crash rule judged, in m/s: the
    /// fastest the body or roof moved into anything on this step, scrapes left out.
    pub fn finish_external_step(&mut self, sample: &PhysicsSample) -> f32 {
        // The body and the tank are still as the step started.
        let body = &self.physics.bodies[self.car.chassis];
        let motion_before = MotionBeforeStep {
            linear_velocity_m_s: Vector::from_array(sample.linear_velocity_before_step_m_s),
            angular_velocity_rad_s: Vector::from_array(sample.angular_velocity_before_step_rad_s),
            centre_of_mass_m: body.center_of_mass() + body.rotation() * self.gas_shift_m(),
        };
        self.take_sample(sample);
        self.update_g_load(self.gas_shift_m());
        let touching_after = self.wheels_touching();
        self.pending_push = self.update_triggers();
        let scrape_rule = self.scrape_rule();
        let body_pose = BodyPose {
            pose: *self.physics.bodies[self.car.chassis].position(),
            tilt_rad: self.tilt_rad(),
        };
        let contacts =
            sampled_body_contacts(sample.contacts(), &motion_before, &scrape_rule, &body_pose);
        self.apply_event_rules(&motion_before, touching_after, &contacts);
        self.update_traversal(touching_after);
        self.step_count += 1;
        contacts.impact_speed_m_s
    }

    /// From the dry car's centre of mass to the centre of mass now, body frame: the other
    /// engine's tank gas weighs under the pressure air model, and its velocities are of
    /// the centre of mass with the gas.
    fn gas_shift_m(&self) -> Vector {
        let Some(air) = &self.mode.pressure_air else {
            return Vector::ZERO;
        };
        let chassis = &self.car.config().chassis;
        Vector::from_array(air.centre_of_mass_shift_m(
            chassis.center_of_mass_offset_m,
            chassis.dry_mass_kg,
            self.tank.air_kg(),
        ))
    }

    /// Where the centre of mass is now, body frame, with the tank's gas.
    pub(crate) fn centre_of_mass_body_m(&self) -> Vector {
        let chassis = &self.car.config().chassis;
        Vector::from_array(chassis.center_of_mass_offset_m) + self.gas_shift_m()
    }

    /// Puts the sample's state into the car, its wheels, valves and tank.
    fn take_sample(&mut self, sample: &PhysicsSample) {
        let [x, y, z, w] = sample.rotation_xyzw;
        // Not normalised again: the engine's quaternion is kept bit for bit.
        let pose = Pose3::from_parts(
            Vector::from_array(sample.position_m),
            Rotation::from_xyzw(x, y, z, w),
        );
        let body = &mut self.physics.bodies[self.car.chassis];
        body.set_position(pose, true);
        body.set_linvel(Vector::from_array(sample.linear_velocity_m_s), true);
        body.set_angvel(Vector::from_array(sample.angular_velocity_rad_s), true);
        self.car.set_external_wheels(ExternalWheels {
            touching: sample.wheel_contact,
            compression_m: sample.suspension_m,
            body_touching: sample.contacts().iter().any(ContactPoint::is_touching),
            body_on_solid: sample
                .contacts()
                .iter()
                .any(|contact| contact.solid && contact.is_touching()),
        });
        self.car.set_valve_openings(sample.valve_openings);
        self.tank
            .restore(sample.air_kg, sample.air_used_kg, sample.tank_idle_s);
    }

    /// The car after a Rapier step as the sample another engine would give, for the test
    /// that both paths agree.
    #[cfg(test)]
    pub(crate) fn physics_sample(&self) -> PhysicsSample {
        let body = &self.physics.bodies[self.car.chassis];
        let rotation = body.rotation();
        let (air_kg, air_used_kg, tank_idle_s) = self.tank.stored();
        let before = self.motion_before_last_step.expect("the world has stepped");
        let mut sample = PhysicsSample {
            position_m: body.translation().to_array(),
            rotation_xyzw: [rotation.x, rotation.y, rotation.z, rotation.w],
            linear_velocity_m_s: body.linvel().to_array(),
            angular_velocity_rad_s: body.angvel().to_array(),
            linear_velocity_before_step_m_s: before.linear_velocity_m_s.to_array(),
            angular_velocity_before_step_rad_s: before.angular_velocity_rad_s.to_array(),
            wheel_contact: self.wheels_touching(),
            suspension_m: self.car.compression_lengths_m(),
            valve_openings: self.car.effective_throttles(),
            air_kg,
            air_used_kg,
            tank_idle_s,
            ..PhysicsSample::default()
        };
        // Only touching points are listed, so their distance is zero. Rapier says whether
        // the car touches an obstacle, not which point does.
        let solid = self.chassis_touching_obstacle();
        for point in self.chassis_contact_points() {
            sample.contacts[sample.contact_count] = ContactPoint {
                position_m: point.point_m,
                distance_m: 0.0,
                roof: point.part == ChassisPart::Roof,
                normal: [0.0, -1.0, 0.0],
                solid,
            };
            sample.contact_count += 1;
        }
        sample
    }
}

impl ContactPoint {
    fn is_touching(&self) -> bool {
        self.distance_m <= crate::contacts::TOUCH_DISTANCE_M
    }
}

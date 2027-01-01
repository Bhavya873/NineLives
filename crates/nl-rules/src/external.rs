//! What an engine that moves the car exchanges with the rules each physics step: the
//! command it applies and the state it reached, both also as rows of `f32` for `cpp/`.

use serde::Serialize;

use crate::contacts::TOUCH_DISTANCE_M;
use crate::conventions::{NOZZLE_COUNT, WHEEL_COUNT};
use crate::math::{Rotation, Vector};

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
#[derive(Debug, Clone, Copy, Default, PartialEq, Serialize)]
pub struct Push {
    /// Change of momentum, in N·s.
    pub impulse_n_s: [f32; 3],
    /// Change of angular momentum about the centre of mass, in N·m·s.
    pub angular_n_m_s: [f32; 3],
}

impl Push {
    /// This push, given in the body frame, in the world frame of a car turned by
    /// `rotation_xyzw`.
    pub fn turned(self, rotation_xyzw: [f32; 4]) -> Push {
        let [x, y, z, w] = rotation_xyzw;
        let rotation = Rotation::from_xyzw(x, y, z, w);
        let turn = |v: [f32; 3]| (rotation * Vector::from_array(v)).to_array();
        Push {
            impulse_n_s: turn(self.impulse_n_s),
            angular_n_m_s: turn(self.angular_n_m_s),
        }
    }

    /// Both pushes at once.
    pub fn add(&mut self, other: Push) {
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

    /// The contact points that are real.
    pub fn contacts(&self) -> &[ContactPoint] {
        &self.contacts[..self.contact_count.min(MAX_BODY_CONTACTS)]
    }
}

/// The next `N` values; zeros past the end, which `from_row`'s length check rules out.
fn take<const N: usize>(values: &mut impl Iterator<Item = f32>) -> [f32; N] {
    std::array::from_fn(|_| values.next().unwrap_or_default())
}

impl ContactPoint {
    /// The surfaces are close enough to count as touching.
    pub fn is_touching(&self) -> bool {
        self.distance_m <= TOUCH_DISTANCE_M
    }
}

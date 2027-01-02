//! Where the car comes back after a crash or a reset (SPEC §7.9).
//!
//! A checkpoint is only the car's pose and velocities. Respawning places the car there
//! with a full tank; everything else (mode, clock, random generator, stats) carries on.

use serde::{Deserialize, Serialize};

use crate::pose::Pose;

/// The car's pose and motion at the last checkpoint, in world coordinates.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Checkpoint {
    /// Where the centre of mass is and which way the car faces.
    pub pose: Pose,
    /// Velocity: the car's own when set from the car, 0 for a course checkpoint line.
    pub linear_velocity_m_s: [f32; 3],
    /// Angular velocity.
    pub angular_velocity_rad_s: [f32; 3],
}

/// Why the car could not be placed.
#[derive(Debug, thiserror::Error)]
pub enum PlaceCarError {
    #[error("place_car: `{what}` contains a NaN or infinite number")]
    NotFinite { what: &'static str },

    #[error("place_car: the rotation quaternion has zero length; use [0, 0, 0, 1] for no rotation")]
    ZeroRotation,

    /// A driving stage could not build its course (a broken pieces.json).
    #[error("episode course: {0}")]
    BadCourse(String),

    /// A stage G scenario could not be drawn or flown; the message says why.
    #[error("{0}")]
    Scenario(String),

    #[error(
        "scenario seed {seed} is impossible: its plate gives more spin than the car can shed \
         before it comes down, and the finish is out of reach"
    )]
    ImpossibleScenario { seed: u64 },
}

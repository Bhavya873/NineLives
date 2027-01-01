//! The Nine Lives rules, without a physics engine.
//!
//! Everything here takes plain numbers, so whatever moves the car (Rapier in `nl-sim`
//! today) can be replaced without touching a rule. `nl-control` and `nl-policy` use only
//! this crate.

pub mod conventions;
pub mod course;
pub mod course_mesh;
pub mod hash;
pub mod input;
pub mod math;
pub mod modes;
pub mod reward;
pub mod spin_axis;
pub mod tank;
pub mod vehicle_config;

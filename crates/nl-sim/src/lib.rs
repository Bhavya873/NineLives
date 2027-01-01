//! The Nine Lives simulation.
//!
//! This crate is the only place where physics, thruster forces, the air tank,
//! events, observations and rewards are computed. Python (through `nl-py`) and
//! the browser (through `nl-wasm`) both call into it.

pub mod car;
pub mod car_state;
pub mod contacts;
pub mod course_build;
pub mod diagnostics;
pub mod driver_bot;
pub mod episode;
mod floor_hook;
pub mod forecast;
pub mod golden_trace;
pub mod obs;
pub mod play_moment;
pub mod scenarios;
mod stage_start;
pub mod thrusters;
pub mod training;
pub mod world;

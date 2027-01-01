//! The Nine Lives simulation.
//!
//! The Rapier car, world and ground queries, and everything that flies a world. The rules
//! that need no engine are in `nl-rules`. Python (through `nl-py`) and the browser
//! (through `nl-wasm`) call into both.

pub mod car;
pub mod contacts;
pub mod control;
pub mod course_build;
pub mod diagnostics;
pub mod driver_bot;
pub mod episode;
pub mod eval;
mod floor_hook;
pub mod golden_trace;
mod ground;
pub mod moment;
pub mod obs;
pub mod play_moment;
#[cfg(test)]
mod pressure_trace_tests;
pub mod scenarios;
mod stage_start;
pub mod thrusters;
pub mod training;
pub mod world;

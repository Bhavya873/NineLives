//! The Nine Lives rules, without a physics engine.
//!
//! Everything here takes plain numbers, so whatever moves the car (Rapier in `nl-sim`
//! today) can be replaced without touching a rule. `nl-control` and `nl-policy` use only
//! this crate.

pub mod actuator_model;
pub mod car_state;
pub mod chaos;
pub mod chassis_mass;
pub mod checkpoint;
pub mod contacts;
pub mod conventions;
pub mod course;
pub mod course_build;
pub mod course_gen;
pub mod course_mesh;
pub mod course_solids;
pub mod course_triggers;
pub mod driver_bot;
pub mod driving_stages;
pub mod events;
pub mod external;
pub mod flight_stage;
pub mod forecast;
pub mod g_load;
pub mod ground;
pub mod hash;
pub mod hop_boost;
pub mod hop_profile;
pub mod input;
pub mod landing;
pub mod math;
pub mod modes;
pub mod obs;
pub mod obstacles;
pub mod outside_forces;
pub mod play_moment;
pub mod play_starts;
pub mod pose;
pub mod pressure_air;
pub mod provenance;
pub mod randomization;
pub mod reward;
pub mod save_limit;
pub mod scenario;
pub mod scenario_gen;
pub mod scenario_verdict;
pub mod scenarios;
pub mod spin_axis;
pub mod tank;
pub mod thrusters;
pub mod traversal;
pub mod vehicle_config;
pub mod wind;

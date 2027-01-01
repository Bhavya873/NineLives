//! Writes down how the valves and the air tank answer a fixed set of commands, for the
//! MuJoCo simulator's C++ tests to match (`cpp/tests/test_trace.cpp`, docs/adr/004).
//! This test fails when the committed file no longer matches the sim. Regenerate with
//! `UPDATE_ACTUATOR_TRACE=1 cargo test -p nl-sim --test actuator_trace`.

#![allow(clippy::unwrap_used)]

use std::fmt::Write as _;

use nl_rules::conventions::DEFAULT_GROUND_FRICTION;
use nl_rules::conventions::{GRAVITY_M_S2, NOZZLE_COUNT, NOZZLE_NAMES, PHYSICS_DT_S};
use nl_rules::input::InputFrame;
use nl_rules::modes::{DEFAULT_MODES_TOML, ModeParams, ModesConfig};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};
use nl_sim::world::World;
use rapier3d::control::{DynamicRayCastVehicleController, WheelTuning};
use rapier3d::prelude::{RigidBodyHandle, Vector};

const TRACE_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../cpp/tests/data/nlsim_actuators.csv"
);
/// Physics steps per mode: enough to run the realistic tank dry.
const STEPS: u32 = 720;
/// High enough that the car never comes down, so nothing refills or locks the thrusters.
const START_HEIGHT_M: f32 = 1000.0;

/// Commands that move every valve, include out-of-range values, and hold full thrust
/// long enough to empty the tank.
fn command(step: u32) -> [f32; NOZZLE_COUNT] {
    let mut throttles = [0.0; NOZZLE_COUNT];
    for (nozzle, throttle) in throttles.iter_mut().enumerate() {
        let phase = (step / 30 + nozzle as u32) % 5;
        *throttle = match step {
            0..240 => [0.0, 0.25, 1.0, 1.5, -0.5][phase as usize],
            240..600 => 1.0,
            _ => [0.0, 0.6, 0.0, 1.0, 0.1][phase as usize],
        };
    }
    throttles
}

fn append_mode(trace: &mut String, name: &str, mode: ModeParams) {
    let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap();
    let mut world = World::new_on_flat_ground(&vehicle, mode, DEFAULT_GROUND_FRICTION, 0);
    world
        .place_car(
            [0.0, START_HEIGHT_M, 0.0],
            [0.0, 0.0, 0.0, 1.0],
            [0.0; 3],
            [0.0; 3],
        )
        .unwrap();
    for step in 0..STEPS {
        let commanded = command(step);
        world.set_controller_throttles(commanded);
        world.step(InputFrame::default());
        write!(trace, "{name}").unwrap();
        for value in commanded.iter().chain(&world.effective_throttles()) {
            write!(trace, ",{value}").unwrap();
        }
        writeln!(trace, ",{},{}", world.air_kg(), world.air_used_kg()).unwrap();
    }
}

/// The roll influence Rapier gives every raycast wheel; nl-sim leaves it as it is. The
/// field is private, so read it from the wheel's serialized form.
fn rapier_roll_influence() -> f64 {
    let mut controller = DynamicRayCastVehicleController::new(RigidBodyHandle::default());
    controller.add_wheel(
        Vector::ZERO,
        -Vector::Y,
        Vector::Z,
        1.0,
        1.0,
        &WheelTuning::default(),
    );
    let wheel = serde_json::to_value(controller.wheels()[0]).unwrap();
    wheel["roll_influence"].as_f64().unwrap()
}

fn build_trace() -> String {
    let modes = ModesConfig::from_toml_str(DEFAULT_MODES_TOML).unwrap();
    // The first line pins the constants the C++ code repeats.
    let mut trace = format!(
        "{PHYSICS_DT_S},{GRAVITY_M_S2},{:.6},{}\n",
        rapier_roll_influence(),
        NOZZLE_NAMES.join(",")
    );
    append_mode(&mut trace, "realistic", modes.realistic);
    append_mode(&mut trace, "arcade", modes.arcade);
    trace
}

#[test]
fn the_committed_actuator_trace_matches_the_sim() {
    let trace = build_trace();
    if std::env::var_os("UPDATE_ACTUATOR_TRACE").is_some() {
        std::fs::write(TRACE_PATH, &trace).unwrap();
    }

    let committed = std::fs::read_to_string(TRACE_PATH).unwrap();

    assert_eq!(committed, trace, "stale: run with UPDATE_ACTUATOR_TRACE=1");
}

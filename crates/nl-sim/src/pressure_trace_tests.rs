//! The pressure air model in the predictor, and the trace of its thrust and gas that the C++
//! simulator replays (`cpp/tests/test_pressure_air.cpp`). The trace comes from the
//! predictor alone: no Rapier world is stepped. This test fails when the committed file no
//! longer matches. Regenerate with `UPDATE_PRESSURE_TRACE=1 cargo test -p nl-sim --lib`.

#![allow(clippy::unwrap_used)]

use std::fmt::Write as _;

use crate::world::{SnapshotError, World};
use nl_rules::conventions::{DEFAULT_GROUND_FRICTION, NOZZLE_COUNT};
use nl_rules::hop_boost::combine_throttles;
use nl_rules::modes::{ModeParams, ModesConfig, ModesConfigError};
use nl_rules::vehicle_config::VehicleConfig;

const REPORTED_VEHICLE_TOML: &str = include_str!("../../../configs/vehicle_reported.toml");
const REPORTED_MODES_TOML: &str = include_str!("../../../configs/modes_reported.toml");
const PRESSURE_AIR_TOML: &str = include_str!("../../../configs/pressure_air.toml");
const TRACE_PATH: &str = concat!(
    env!("CARGO_MANIFEST_DIR"),
    "/../../cpp/tests/data/nlsim_pressure_air.csv"
);

/// One stretch of the trace: a car high in the air, with shut valves.
struct Segment {
    height_m: f32,
    air_kg: f32,
    capacity_kg: f32,
    thrust_scale: f32,
    unlimited_air: bool,
    force_factor: f32,
    stuck_nozzle: Option<usize>,
    boost_held: bool,
    intervals: u32,
}

const PLAIN: Segment = Segment {
    height_m: 100.0,
    air_kg: 250.0,
    capacity_kg: 250.0,
    thrust_scale: 1.0,
    unlimited_air: false,
    force_factor: 1.0,
    stuck_nozzle: None,
    boost_held: false,
    // A quarter of a second: short enough that the C++ car has hardly changed height,
    // which the predictor holds fixed.
    intervals: 15,
};

fn segments() -> [Segment; 7] {
    [
        PLAIN,
        // Around the regulator's pressure, with Boost held.
        Segment {
            air_kg: 75.0,
            boost_held: true,
            ..PLAIN
        },
        // Below it, and condensing.
        Segment {
            air_kg: 38.0,
            ..PLAIN
        },
        // Run empty.
        Segment {
            air_kg: 20.0,
            intervals: 60,
            ..PLAIN
        },
        // High up, with a nozzle stuck shut.
        Segment {
            height_m: 8000.0,
            stuck_nozzle: Some(8),
            boost_held: true,
            ..PLAIN
        },
        // A drawn car: other nozzle forces and another tank.
        Segment {
            height_m: 2000.0,
            air_kg: 90.0,
            capacity_kg: 300.0,
            force_factor: 1.15,
            ..PLAIN
        },
        // Arcade: twice the thrust from a tank that never drains.
        Segment {
            thrust_scale: 2.0,
            unlimited_air: true,
            ..PLAIN
        },
    ]
}

fn pressure_mode() -> ModeParams {
    let text = format!("{REPORTED_MODES_TOML}\n{PRESSURE_AIR_TOML}");
    ModesConfig::from_toml_str(&text).unwrap().realistic
}

/// A world with the car of `segment` placed in the air, before any step.
fn placed(segment: &Segment) -> World {
    let mut vehicle = VehicleConfig::from_toml_str(REPORTED_VEHICLE_TOML).unwrap();
    for (index, nozzle) in vehicle.thrusters.nozzles.iter_mut().enumerate() {
        nozzle.max_force_n *= segment.force_factor;
        if segment.stuck_nozzle == Some(index) {
            nozzle.max_force_n = 0.0;
        }
    }
    let mode = ModeParams {
        thrust_scale: segment.thrust_scale,
        unlimited_air: segment.unlimited_air,
        tank_capacity_kg: segment.capacity_kg,
        ..pressure_mode()
    };
    let mut world = World::new_on_flat_ground(&vehicle, mode, DEFAULT_GROUND_FRICTION, 0);
    world
        .place_car(
            [0.0, segment.height_m, 0.0],
            [0.0, 0.0, 0.0, 1.0],
            [0.0; 3],
            [0.0; 3],
        )
        .unwrap();
    world.set_air_kg(segment.air_kg);
    world
}

/// Commands that move every valve: full lift, then uneven lift with the side and rear
/// nozzles.
fn controller(interval: u32) -> [f32; NOZZLE_COUNT] {
    if interval % 10 < 6 {
        [1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    } else {
        [0.3, 1.0, 0.6, 1.0, 0.8, 0.0, 0.2, 0.0, 0.5, 0.7]
    }
}

fn build_trace() -> String {
    let mut trace = String::from(
        "height_m,air_start_kg,capacity_kg,thrust_scale,unlimited_air,force_factor,\
         stuck_nozzle,interval,throttles x10,force_x_n,force_y_n,force_z_n,air_left_kg,\
         air_used_kg\n",
    );
    for segment in segments() {
        let mut state = placed(&segment).actuator_state();
        state.boost_held = segment.boost_held;
        for interval in 0..segment.intervals {
            let asked = controller(interval);
            let predicted = state.run_interval(asked);
            // The feed-forward is the same on both steps of an interval here.
            let commanded = combine_throttles(predicted.mean_feed_forward, asked);
            write!(
                trace,
                "{},{},{},{},{},{},{},{interval}",
                segment.height_m,
                segment.air_kg,
                segment.capacity_kg,
                segment.thrust_scale,
                u8::from(segment.unlimited_air),
                segment.force_factor,
                segment.stuck_nozzle.map_or(-1, |index| index as i32),
            )
            .unwrap();
            for value in commanded.iter().chain(&predicted.mean_wrench[..3]) {
                write!(trace, ",{value}").unwrap();
            }
            writeln!(
                trace,
                ",{},{}",
                predicted.air_left_kg,
                state.tank.air_used_kg()
            )
            .unwrap();
        }
    }
    trace
}

#[test]
fn the_committed_pressure_trace_matches_the_predictor() {
    let trace = build_trace();
    if std::env::var_os("UPDATE_PRESSURE_TRACE").is_some() {
        std::fs::write(TRACE_PATH, &trace).unwrap();
    }

    let committed = std::fs::read_to_string(TRACE_PATH).unwrap();

    assert_eq!(committed, trace, "stale: run with UPDATE_PRESSURE_TRACE=1");
}

#[test]
fn the_trace_reaches_an_empty_tank_and_a_gate_above_one() {
    let mut low = placed(&segments()[3]).actuator_state();
    for interval in 0..segments()[3].intervals {
        low.run_interval(controller(interval));
    }
    let high = placed(&segments()[4]).actuator_state();

    let empty = low.predict(controller(0));

    assert_eq!(empty.final_tank_gate, 0.0);
    assert_eq!(empty.air_used_kg, 0.0);
    assert!(empty.air_left_kg > 5.0, "{empty:?}");
    assert!(high.predict([0.0; NOZZLE_COUNT]).final_tank_gate > 1.05);
}

#[test]
fn a_world_with_the_pressure_model_cannot_be_saved() {
    let world = placed(&PLAIN);

    let saved = world.snapshot();

    assert!(matches!(saved, Err(SnapshotError::PressureAir)));
}

#[test]
fn a_table_the_parser_does_not_know_is_refused() {
    let text = format!("{REPORTED_MODES_TOML}\n[pressure]\n");

    let error = ModesConfig::from_toml_str(&text).unwrap_err();

    assert!(matches!(error, ModesConfigError::Parse(_)), "{error}");
}

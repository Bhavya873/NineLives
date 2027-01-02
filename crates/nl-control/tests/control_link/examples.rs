//! The committed example messages as values. They are made-up numbers chosen to be told
//! apart, not figures of the car, and no live config feeds them.

use nl_control::ControlCtx;
use nl_control::link::{CommandMessage, Stamp, StateMessage};
use nl_rules::actuator_model::ActuatorState;
use nl_rules::car_state::CarState;
use nl_rules::forecast::LandingView;
use nl_rules::hop_boost::HopBoost;
use nl_rules::input::InputFrame;
use nl_rules::modes::ModeParams;
use nl_rules::obs::Observation;
use nl_rules::pressure_air::{Atmosphere, CurvePoint, PressureAir, PressureCurve};
use nl_rules::tank::AirTank;
use nl_rules::thrusters::Valves;

const ANSWERED: Stamp = Stamp {
    sequence: 4321,
    time_s: 72.5,
};

/// A state with every optional part.
pub fn state_full() -> StateMessage {
    StateMessage {
        stamp: ANSWERED,
        ctx: ControlCtx {
            input: InputFrame {
                throttle: 100,
                steer: -50,
                buttons: 8195,
            },
            state: CarState {
                gravity_dir_body: [0.36, -0.8, 0.48],
                angular_velocity_body_rad_s: [1.5, -2.5, 3.5],
                linear_velocity_body_m_s: [21.0, -4.5, 0.75],
                height_m: 6.25,
                wheel_contact: [true, false, true, false],
                mode_thrust_scale: 2.0,
                tank_gate: 0.875,
            },
            observation: counting_observation(),
            actuators: Some(actuators()),
            landing: Some(LandingView {
                time_s: 0.75,
                gap_m: 5.5,
                normal_body: [0.6, 0.64, -0.48],
                on_obstacle: false,
                edge_m: [1.5, 2.5, 3.5, 4.5],
                limited_air: true,
                air_kg: 150.5,
            }),
        },
    }
}

/// A state with no thruster state and no landing view.
pub fn state_bare() -> StateMessage {
    StateMessage {
        stamp: Stamp {
            sequence: 7,
            time_s: 0.5,
        },
        ctx: ControlCtx {
            input: InputFrame::default(),
            state: CarState {
                gravity_dir_body: [0.0, -1.0, 0.0],
                angular_velocity_body_rad_s: [0.0; 3],
                linear_velocity_body_m_s: [0.0; 3],
                height_m: 0.625,
                wheel_contact: [true, true, false, false],
                mode_thrust_scale: 1.0,
                tank_gate: 1.0,
            },
            observation: [0.0; 43],
            actuators: None,
            landing: None,
        },
    }
}

/// The answer to `state_full`.
pub fn command() -> CommandMessage {
    CommandMessage {
        stamp: ANSWERED,
        throttles: [
            0.0, 0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875, 1.0, 0.0625,
        ],
    }
}

/// 1/64, 2/64, ... 43/64: a different value in every place.
fn counting_observation() -> Observation {
    std::array::from_fn(|index| (index + 1) as f32 / 64.0)
}

fn actuators() -> ActuatorState {
    let mode = mode();
    let mut valves = Valves::default();
    valves.set_openings([0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5]);
    let mut hop_boost = HopBoost::default();
    hop_boost.restore(0.25, 0.75, true);
    let mut tank = AirTank::full(&mode);
    tank.restore(150.5, 109.5, 0.125);
    ActuatorState {
        valves,
        hop_boost,
        tank,
        mode,
        boost_held: false,
        boost_share: 0.625,
        wheels_down: 2,
        thrusters_locked: true,
        altitude_m: 7.5,
        valve_time_constant_s: 0.04,
        exhaust_speed_m_s: 550.0,
        full_push_body_n: std::array::from_fn(|nozzle| {
            std::array::from_fn(|axis| (1000 * nozzle + 100 * (axis + 1)) as f32)
        }),
        lever_body_m: [
            [1.1, 1.2, 1.3],
            [2.1, 2.2, 2.3],
            [3.1, 3.2, 3.3],
            [4.1, 4.2, 4.3],
            [5.1, 5.2, 5.3],
            [6.1, 6.2, 6.3],
            [7.1, 7.2, 7.3],
            [8.1, 8.2, 8.3],
            [9.1, 9.2, 9.3],
            [10.1, 10.2, 10.3],
        ],
    }
}

fn mode() -> ModeParams {
    ModeParams {
        thrust_scale: 2.0,
        unlimited_air: false,
        tank_capacity_kg: 300.0,
        refill_kg_s: 35.0,
        refill_min_wheels: 3,
        refill_delay_s: 0.5,
        empty_fade_fraction: 0.02,
        hop_ff: 0.8,
        hop_s: 0.45,
        hop_cooldown_s: 1.5,
        hop_min_air_kg: 12.0,
        boost_ff: 0.9,
        pressure_air: Some(pressure_air()),
    }
}

fn pressure_air() -> PressureAir {
    let row = |density_kg_m3, pressure_pa, temperature_k| CurvePoint {
        density_kg_m3,
        pressure_pa,
        temperature_k,
    };
    PressureAir {
        full_density_kg_m3: 416.0,
        tank_centre_m: [-0.3, 0.1, 0.2],
        regulator_pressure_pa: 3_000_000.0,
        gas_constant_j_per_kg_k: 297.0,
        exit_area_ratio: 4.0,
        vacuum_thrust_coefficient: 1.5,
        flow_coefficient: 0.7,
        lowest_pressure_ratio: 2.5,
        full_thrust_per_throat_pa: 4_800_000.0,
        atmosphere: Atmosphere {
            sea_level_pressure_pa: 100_000.0,
            sea_level_temperature_k: 288.0,
            lapse_rate_k_per_m: 0.005,
            top_m: 10_000.0,
            pressure_exponent: 5.25,
        },
        curve: PressureCurve::new(&[
            row(2.0, 30_000.0, 70.0),
            row(40.0, 900_000.0, 105.0),
            row(420.0, 50_000_000.0, 295.0),
        ])
        .unwrap(),
    }
}

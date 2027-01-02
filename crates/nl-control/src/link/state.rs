//! The state message: what `ControlCtx` holds, then the section reserved for sensor
//! readings.

use nl_rules::car_state::CarState;
use nl_rules::forecast::LandingView;
use nl_rules::input::InputFrame;

use super::actuators::{ACTUATOR_BYTES, read_actuators, write_actuators};
use super::frame::{Kind, LinkError, Stamp, open, seal};
use super::wire::{Reader, Writer};
use crate::ControlCtx;

/// The length of a state message, in bytes.
pub const STATE_BYTES: usize = 1310;

/// The bytes of a landing view.
const LANDING_BYTES: usize = 42;
/// Version 1 defines no sensor readings, so the reserved section holds none.
const SENSOR_BYTE_COUNT: u16 = 0;

/// What the simulator tells the control program on a control step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StateMessage {
    pub stamp: Stamp,
    /// The simulator's exact state; no part of it is a modelled sensor.
    pub ctx: ControlCtx,
}

impl StateMessage {
    /// The message's bytes. Refuses a state that `decode` would refuse.
    pub fn encode(&self) -> Result<Vec<u8>, LinkError> {
        seal(Kind::State, self.stamp, STATE_BYTES, |writer| {
            let ControlCtx {
                input,
                state,
                observation,
                actuators,
                landing,
            } = &self.ctx;
            writer.bytes(&input.to_bytes());
            write_car_state(writer, state);
            writer.f32s(observation);
            writer.optional(actuators.as_ref(), ACTUATOR_BYTES, write_actuators)?;
            writer.optional(landing.as_ref(), LANDING_BYTES, write_landing)?;
            writer.u16(SENSOR_BYTE_COUNT);
            Ok(())
        })
    }

    /// The state in `bytes`, if they are an unbroken state message of this version.
    pub fn decode(bytes: &[u8]) -> Result<StateMessage, LinkError> {
        let (stamp, mut reader) = open(bytes, Kind::State, STATE_BYTES)?;
        let ctx = ControlCtx {
            input: InputFrame::from_bytes(reader.array()?),
            state: read_car_state(&mut reader)?,
            observation: reader.f32s()?,
            actuators: reader.optional("has_actuators", ACTUATOR_BYTES, read_actuators)?,
            landing: reader.optional("has_landing", LANDING_BYTES, read_landing)?,
        };
        read_sensor_section(&mut reader)?;
        Ok(StateMessage { stamp, ctx })
    }
}

fn write_car_state(writer: &mut Writer, state: &CarState) {
    let CarState {
        gravity_dir_body,
        angular_velocity_body_rad_s,
        linear_velocity_body_m_s,
        height_m,
        wheel_contact,
        mode_thrust_scale,
        tank_gate,
    } = state;
    writer.f32s(gravity_dir_body);
    writer.f32s(angular_velocity_body_rad_s);
    writer.f32s(linear_velocity_body_m_s);
    writer.f32(*height_m);
    for touching in wheel_contact {
        writer.flag(*touching);
    }
    writer.f32(*mode_thrust_scale);
    writer.f32(*tank_gate);
}

fn read_car_state(reader: &mut Reader<'_>) -> Result<CarState, LinkError> {
    Ok(CarState {
        gravity_dir_body: reader.f32s()?,
        angular_velocity_body_rad_s: reader.f32s()?,
        linear_velocity_body_m_s: reader.f32s()?,
        height_m: reader.f32()?,
        wheel_contact: [
            reader.flag("state.wheel_contact")?,
            reader.flag("state.wheel_contact")?,
            reader.flag("state.wheel_contact")?,
            reader.flag("state.wheel_contact")?,
        ],
        mode_thrust_scale: reader.f32()?,
        tank_gate: reader.f32()?,
    })
}

fn write_landing(writer: &mut Writer, landing: &LandingView) -> Result<(), LinkError> {
    let LandingView {
        time_s,
        gap_m,
        normal_body,
        on_obstacle,
        edge_m,
        limited_air,
        air_kg,
    } = landing;
    writer.f32(*time_s);
    writer.f32(*gap_m);
    writer.f32s(normal_body);
    writer.flag(*on_obstacle);
    writer.f32s(edge_m);
    writer.flag(*limited_air);
    writer.f32(*air_kg);
    Ok(())
}

fn read_landing(reader: &mut Reader<'_>) -> Result<LandingView, LinkError> {
    Ok(LandingView {
        time_s: reader.f32()?,
        gap_m: reader.f32()?,
        normal_body: reader.f32s()?,
        on_obstacle: reader.flag("landing.on_obstacle")?,
        edge_m: reader.f32s()?,
        limited_air: reader.flag("landing.limited_air")?,
        air_kg: reader.f32()?,
    })
}

fn read_sensor_section(reader: &mut Reader<'_>) -> Result<(), LinkError> {
    let byte_count = reader.u16()?;
    if byte_count != SENSOR_BYTE_COUNT {
        return Err(LinkError::BadValue {
            field: "sensors.byte_count",
            found: u64::from(byte_count),
            rule: "must be 0: this version defines no sensor readings",
        });
    }
    Ok(())
}

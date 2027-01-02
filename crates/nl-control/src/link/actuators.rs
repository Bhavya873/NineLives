//! The thrusters' own state inside a state message: `ActuatorState` with its mode and,
//! if the mode has one, its pressure air model.

use nl_rules::actuator_model::ActuatorState;
use nl_rules::conventions::NOZZLE_COUNT;
use nl_rules::hop_boost::HopBoost;
use nl_rules::modes::ModeParams;
use nl_rules::pressure_air::{Atmosphere, CURVE_CAPACITY, CurvePoint, PressureAir, PressureCurve};
use nl_rules::tank::AirTank;
use nl_rules::thrusters::Valves;

use super::frame::LinkError;
use super::wire::{Reader, Writer};

/// The bytes of an actuator state.
pub(super) const ACTUATOR_BYTES: usize = 1004;
/// The bytes of a pressure air model.
const PRESSURE_AIR_BYTES: usize = 641;
/// The bytes of one row of the tank's curve.
const CURVE_ROW_BYTES: usize = 12;

pub(super) fn write_actuators(
    writer: &mut Writer,
    actuators: &ActuatorState,
) -> Result<(), LinkError> {
    let ActuatorState {
        valves,
        hop_boost,
        tank,
        mode,
        boost_held,
        boost_share,
        wheels_down,
        thrusters_locked,
        altitude_m,
        valve_time_constant_s,
        exhaust_speed_m_s,
        full_push_body_n,
        lever_body_m,
    } = actuators;
    writer.f32s(&valves.effective_throttles());
    writer.f32(hop_boost.hop_time_left_s());
    writer.f32(hop_boost.hop_cooldown_left_s());
    writer.flag(hop_boost.boost_active());
    let (air_kg, air_used_kg, idle_s) = tank.stored();
    writer.f32s(&[air_kg, air_used_kg, idle_s]);
    write_mode(writer, mode)?;
    writer.flag(*boost_held);
    writer.f32(*boost_share);
    writer.wheel_count("actuators.wheels_down", *wheels_down)?;
    writer.flag(*thrusters_locked);
    writer.f32(*altitude_m);
    writer.f32(*valve_time_constant_s);
    writer.f32(*exhaust_speed_m_s);
    for vector in full_push_body_n.iter().chain(lever_body_m) {
        writer.f32s(vector);
    }
    writer.optional(
        mode.pressure_air.as_ref(),
        PRESSURE_AIR_BYTES,
        write_pressure_air,
    )
}

pub(super) fn read_actuators(reader: &mut Reader<'_>) -> Result<ActuatorState, LinkError> {
    let mut valves = Valves::default();
    valves.set_openings(reader.f32s()?);
    let mut hop_boost = HopBoost::default();
    hop_boost.restore(
        reader.f32()?,
        reader.f32()?,
        reader.flag("actuators.hop_boost.boost_active")?,
    );
    let [air_kg, air_used_kg, idle_s] = reader.f32s()?;
    let mut mode = read_mode(reader)?;
    let mut tank = AirTank::full(&mode);
    tank.restore(air_kg, air_used_kg, idle_s);
    let boost_held = reader.flag("actuators.boost_held")?;
    let boost_share = reader.f32()?;
    let wheels_down = reader.wheel_count("actuators.wheels_down")?;
    let thrusters_locked = reader.flag("actuators.thrusters_locked")?;
    let altitude_m = reader.f32()?;
    let valve_time_constant_s = reader.f32()?;
    let exhaust_speed_m_s = reader.f32()?;
    let full_push_body_n = read_per_nozzle(reader)?;
    let lever_body_m = read_per_nozzle(reader)?;
    mode.pressure_air = reader.optional(
        "actuators.has_pressure_air",
        PRESSURE_AIR_BYTES,
        read_pressure_air,
    )?;
    Ok(ActuatorState {
        valves,
        hop_boost,
        tank,
        mode,
        boost_held,
        boost_share,
        wheels_down,
        thrusters_locked,
        altitude_m,
        valve_time_constant_s,
        exhaust_speed_m_s,
        full_push_body_n,
        lever_body_m,
    })
}

/// One x, y, z vector for each nozzle.
fn read_per_nozzle(reader: &mut Reader<'_>) -> Result<[[f32; 3]; NOZZLE_COUNT], LinkError> {
    let mut vectors = [[0.0; 3]; NOZZLE_COUNT];
    for vector in &mut vectors {
        *vector = reader.f32s()?;
    }
    Ok(vectors)
}

/// The mode without its pressure air model, which ends the actuator state.
fn write_mode(writer: &mut Writer, mode: &ModeParams) -> Result<(), LinkError> {
    let ModeParams {
        thrust_scale,
        unlimited_air,
        tank_capacity_kg,
        refill_kg_s,
        refill_min_wheels,
        refill_delay_s,
        empty_fade_fraction,
        hop_ff,
        hop_s,
        hop_cooldown_s,
        hop_min_air_kg,
        boost_ff,
        pressure_air: _,
    } = mode;
    writer.f32(*thrust_scale);
    writer.flag(*unlimited_air);
    writer.f32s(&[*tank_capacity_kg, *refill_kg_s]);
    writer.wheel_count("actuators.mode.refill_min_wheels", *refill_min_wheels)?;
    writer.f32s(&[
        *refill_delay_s,
        *empty_fade_fraction,
        *hop_ff,
        *hop_s,
        *hop_cooldown_s,
        *hop_min_air_kg,
        *boost_ff,
    ]);
    Ok(())
}

fn read_mode(reader: &mut Reader<'_>) -> Result<ModeParams, LinkError> {
    Ok(ModeParams {
        thrust_scale: reader.f32()?,
        unlimited_air: reader.flag("actuators.mode.unlimited_air")?,
        tank_capacity_kg: reader.f32()?,
        refill_kg_s: reader.f32()?,
        refill_min_wheels: reader.wheel_count("actuators.mode.refill_min_wheels")?,
        refill_delay_s: reader.f32()?,
        empty_fade_fraction: reader.f32()?,
        hop_ff: reader.f32()?,
        hop_s: reader.f32()?,
        hop_cooldown_s: reader.f32()?,
        hop_min_air_kg: reader.f32()?,
        boost_ff: reader.f32()?,
        pressure_air: None,
    })
}

fn write_pressure_air(writer: &mut Writer, air: &PressureAir) -> Result<(), LinkError> {
    let PressureAir {
        full_density_kg_m3,
        tank_centre_m,
        regulator_pressure_pa,
        gas_constant_j_per_kg_k,
        exit_area_ratio,
        vacuum_thrust_coefficient,
        flow_coefficient,
        lowest_pressure_ratio,
        full_thrust_per_throat_pa,
        atmosphere,
        curve,
    } = air;
    let Atmosphere {
        sea_level_pressure_pa,
        sea_level_temperature_k,
        lapse_rate_k_per_m,
        top_m,
        pressure_exponent,
    } = atmosphere;
    writer.f32(*full_density_kg_m3);
    writer.f32s(tank_centre_m);
    writer.f32s(&[
        *regulator_pressure_pa,
        *gas_constant_j_per_kg_k,
        *exit_area_ratio,
        *vacuum_thrust_coefficient,
        *flow_coefficient,
        *lowest_pressure_ratio,
        *full_thrust_per_throat_pa,
        *sea_level_pressure_pa,
        *sea_level_temperature_k,
        *lapse_rate_k_per_m,
        *top_m,
        *pressure_exponent,
    ]);
    // A curve has at most CURVE_CAPACITY rows, so the count fits one byte.
    writer.u8(curve.rows().len() as u8);
    for row in curve.rows() {
        writer.f32s(&[row.density_kg_m3, row.pressure_pa, row.temperature_k]);
    }
    writer.zeros((CURVE_CAPACITY - curve.rows().len()) * CURVE_ROW_BYTES);
    Ok(())
}

fn read_pressure_air(reader: &mut Reader<'_>) -> Result<PressureAir, LinkError> {
    Ok(PressureAir {
        full_density_kg_m3: reader.f32()?,
        tank_centre_m: reader.f32s()?,
        regulator_pressure_pa: reader.f32()?,
        gas_constant_j_per_kg_k: reader.f32()?,
        exit_area_ratio: reader.f32()?,
        vacuum_thrust_coefficient: reader.f32()?,
        flow_coefficient: reader.f32()?,
        lowest_pressure_ratio: reader.f32()?,
        full_thrust_per_throat_pa: reader.f32()?,
        atmosphere: Atmosphere {
            sea_level_pressure_pa: reader.f32()?,
            sea_level_temperature_k: reader.f32()?,
            lapse_rate_k_per_m: reader.f32()?,
            top_m: reader.f32()?,
            pressure_exponent: reader.f32()?,
        },
        curve: read_curve(reader)?,
    })
}

/// The row count, then room for `CURVE_CAPACITY` rows.
fn read_curve(reader: &mut Reader<'_>) -> Result<PressureCurve, LinkError> {
    let count = reader.u8()?;
    let mut rows = [CurvePoint::default(); CURVE_CAPACITY];
    // A count past the capacity leaves no rows, which `new` refuses.
    let in_use = rows.get_mut(..usize::from(count)).unwrap_or_default();
    for row in in_use.iter_mut() {
        let [density_kg_m3, pressure_pa, temperature_k] = reader.f32s()?;
        *row = CurvePoint {
            density_kg_m3,
            pressure_pa,
            temperature_k,
        };
    }
    let curve = PressureCurve::new(in_use).ok_or(LinkError::BadValue {
        field: "actuators.mode.pressure_air.curve_rows",
        found: u64::from(count),
        rule: "must be 2 to 48",
    })?;
    reader.zeros(
        "actuators.mode.pressure_air.curve",
        (CURVE_CAPACITY - curve.rows().len()) * CURVE_ROW_BYTES,
    )?;
    Ok(curve)
}

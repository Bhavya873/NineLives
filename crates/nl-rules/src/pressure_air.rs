//! The second air model (`configs/pressure_air.toml`, docs/reported-car.md): the gas left in
//! the tank cools and loses pressure, a regulator feeds choked nozzles, and the outside air
//! thins with height. The same rules and f32 arithmetic as `cpp/src/pressure_air.cpp`. Drag
//! and the car's mass are the other engine's; here the gas' weight only says where the centre
//! of mass is that engine's velocities are of.
//!
//! Every nozzle has the same shape, so its thrust and exhaust speed are the same multiple of
//! its own full push: one gate and one exhaust speed serve them all.

use serde::Deserialize;

/// Most rows the tank's curve may have.
pub const CURVE_CAPACITY: usize = 48;

/// How far, as a share, the curve's last density may stop short of a full tank's.
const FULL_DENSITY_SLACK: f32 = 1e-4;

/// The tank's gas at one density, on the curve it follows as it empties.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct CurvePoint {
    pub density_kg_m3: f32,
    pub pressure_pa: f32,
    pub temperature_k: f32,
}

/// The tank's curve: 2 to `CURVE_CAPACITY` rows, emptiest first.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PressureCurve {
    rows: [CurvePoint; CURVE_CAPACITY],
    len: usize,
}

impl PressureCurve {
    /// A curve of these rows; None for fewer than 2 or more than `CURVE_CAPACITY`.
    pub fn new(rows: &[CurvePoint]) -> Option<PressureCurve> {
        if !(2..=CURVE_CAPACITY).contains(&rows.len()) {
            return None;
        }
        let mut curve = PressureCurve {
            rows: [CurvePoint::default(); CURVE_CAPACITY],
            len: rows.len(),
        };
        curve.rows[..rows.len()].copy_from_slice(rows);
        Some(curve)
    }

    /// The rows in use.
    pub fn rows(&self) -> &[CurvePoint] {
        &self.rows[..self.len]
    }
}

/// The `[pressure_air]` table as written.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct PressureAirTable {
    tank_volume_m3: f32,
    tank_fill_kg: f32,
    tank_centre_m: [f32; 3],
    regulator_pressure_pa: f32,
    nozzle_exit_pressure_pa: f32,
    heat_capacity_ratio: f32,
    nitrogen_gas_constant_j_per_kg_k: f32,
    sea_level_pressure_pa: f32,
    sea_level_temperature_k: f32,
    lapse_rate_k_per_m: f32,
    troposphere_top_m: f32,
    air_gas_constant_j_per_kg_k: f32,
    standard_gravity_m_s2: f32,
    curve: Vec<[f32; 3]>,
}

/// The standard atmosphere's first layer.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Atmosphere {
    pub sea_level_pressure_pa: f32,
    pub sea_level_temperature_k: f32,
    pub lapse_rate_k_per_m: f32,
    /// Above this height the outside pressure stays as it is here.
    pub top_m: f32,
    /// The power that turns a temperature ratio into a pressure ratio.
    pub pressure_exponent: f32,
}

impl Atmosphere {
    fn pressure_pa(&self, height_m: f32) -> f32 {
        let temperature_k =
            self.sea_level_temperature_k - self.lapse_rate_k_per_m * height_m.min(self.top_m);
        self.sea_level_pressure_pa
            * libm::powf(
                temperature_k / self.sea_level_temperature_k,
                self.pressure_exponent,
            )
    }
}

/// A checked model, ready to be asked what the nozzles do.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PressureAir {
    /// The gas' density in a full tank.
    pub full_density_kg_m3: f32,
    /// Where the gas weighs, body frame, from the frame's origin.
    pub tank_centre_m: [f32; 3],
    pub regulator_pressure_pa: f32,
    /// The tank gas' specific gas constant.
    pub gas_constant_j_per_kg_k: f32,
    /// A nozzle's exit area over its throat area.
    pub exit_area_ratio: f32,
    /// Thrust over (nozzle pressure × throat area) with no outside pressure.
    pub vacuum_thrust_coefficient: f32,
    /// Choked mass flow = this × pressure × throat area / sqrt(R × temperature).
    pub flow_coefficient: f32,
    /// The nozzles push only while their pressure is above this many outside pressures.
    pub lowest_pressure_ratio: f32,
    /// A nozzle's thrust over its throat area at the regulator's pressure at sea level, Pa.
    pub full_thrust_per_throat_pa: f32,
    pub atmosphere: Atmosphere,
    pub curve: PressureCurve,
}

/// What the nozzles do at one fill and height.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct NozzleFlow {
    /// Thrust as a multiple of a full tank's at sea level.
    pub gate: f32,
    /// Thrust over mass flow, in m/s; infinite when nothing flows.
    pub exhaust_speed_m_s: f32,
}

impl NozzleFlow {
    const EMPTY: NozzleFlow = NozzleFlow {
        gate: 0.0,
        exhaust_speed_m_s: f32::INFINITY,
    };
}

impl PressureAir {
    /// What the nozzles do with `fill_share` of a full tank's gas left, at `height_m`
    /// above sea level.
    pub fn nozzle_flow(&self, fill_share: f32, height_m: f32) -> NozzleFlow {
        let Some(tank) = self.tank_at(fill_share * self.full_density_kg_m3) else {
            return NozzleFlow::EMPTY;
        };
        let nozzle_pa = tank.pressure_pa.min(self.regulator_pressure_pa);
        let outside_pa = self.atmosphere.pressure_pa(height_m);
        if nozzle_pa <= outside_pa * self.lowest_pressure_ratio {
            return NozzleFlow::EMPTY;
        }
        let thrust_per_throat_pa =
            nozzle_pa * self.vacuum_thrust_coefficient - outside_pa * self.exit_area_ratio;
        let characteristic_speed_m_s =
            (self.gas_constant_j_per_kg_k * tank.temperature_k).sqrt() / self.flow_coefficient;
        NozzleFlow {
            gate: thrust_per_throat_pa / self.full_thrust_per_throat_pa,
            exhaust_speed_m_s: thrust_per_throat_pa / nozzle_pa * characteristic_speed_m_s,
        }
    }

    /// How far `gas_kg` in the tank moves the centre of mass, body frame, of a car that
    /// weighs `dry_mass_kg` without it, centred at `dry_centre_m`.
    pub fn centre_of_mass_shift_m(
        &self,
        dry_centre_m: [f32; 3],
        dry_mass_kg: f32,
        gas_kg: f32,
    ) -> [f32; 3] {
        let share = gas_kg / (dry_mass_kg + gas_kg);
        std::array::from_fn(|axis| (self.tank_centre_m[axis] - dry_centre_m[axis]) * share)
    }

    /// The gas left at `density_kg_m3`, read between the curve's rows; None below its
    /// first row.
    fn tank_at(&self, density_kg_m3: f32) -> Option<CurvePoint> {
        let curve = self.curve.rows();
        let above = curve.partition_point(|point| point.density_kg_m3 < density_kg_m3);
        if above == 0 {
            return curve
                .first()
                .copied()
                .filter(|first| first.density_kg_m3 <= density_kg_m3);
        }
        let Some(high) = curve.get(above) else {
            return curve.last().copied();
        };
        let low = curve[above - 1];
        let share = (density_kg_m3 - low.density_kg_m3) / (high.density_kg_m3 - low.density_kg_m3);
        let between = |from: f32, to: f32| from + share * (to - from);
        Some(CurvePoint {
            density_kg_m3,
            pressure_pa: between(low.pressure_pa, high.pressure_pa),
            temperature_k: between(low.temperature_k, high.temperature_k),
        })
    }

    /// Checks the table and works out the nozzles' shape. The error names the value.
    pub(crate) fn from_table(table: &PressureAirTable) -> Result<PressureAir, String> {
        check_numbers(table)?;
        let curve = read_curve(&table.curve)?;
        let gamma = table.heat_capacity_ratio;
        let spread = gamma - 1.0;
        let half = (gamma + 1.0) / 2.0;
        // Exit over regulator pressure, from which the exit Mach number and area follow.
        let exit_share = table.nozzle_exit_pressure_pa / table.regulator_pressure_pa;
        let exit_mach_squared = 2.0 / spread * (libm::powf(exit_share, -spread / gamma) - 1.0);
        let exit_area_ratio = libm::powf(
            (1.0 + spread / 2.0 * exit_mach_squared) / half,
            half / spread,
        ) / exit_mach_squared.sqrt();
        let momentum = 2.0 * gamma * gamma / spread
            * libm::powf(1.0 / half, (gamma + 1.0) / spread)
            * (1.0 - libm::powf(exit_share, spread / gamma));
        let vacuum_thrust_coefficient = momentum.sqrt() + exit_share * exit_area_ratio;
        let choke_ratio = libm::powf(half, gamma / spread);
        let model = PressureAir {
            full_density_kg_m3: table.tank_fill_kg / table.tank_volume_m3,
            tank_centre_m: table.tank_centre_m,
            regulator_pressure_pa: table.regulator_pressure_pa,
            gas_constant_j_per_kg_k: table.nitrogen_gas_constant_j_per_kg_k,
            exit_area_ratio,
            vacuum_thrust_coefficient,
            flow_coefficient: gamma.sqrt() * libm::powf(1.0 / half, half / spread),
            lowest_pressure_ratio: choke_ratio.max(exit_area_ratio / vacuum_thrust_coefficient),
            full_thrust_per_throat_pa: table.regulator_pressure_pa * vacuum_thrust_coefficient
                - table.sea_level_pressure_pa * exit_area_ratio,
            atmosphere: Atmosphere {
                sea_level_pressure_pa: table.sea_level_pressure_pa,
                sea_level_temperature_k: table.sea_level_temperature_k,
                lapse_rate_k_per_m: table.lapse_rate_k_per_m,
                top_m: table.troposphere_top_m,
                pressure_exponent: table.standard_gravity_m_s2
                    / (table.air_gas_constant_j_per_kg_k * table.lapse_rate_k_per_m),
            },
            curve,
        };
        model.check_reach(table)?;
        Ok(model)
    }

    /// The curve must run from a full tank down to where no height lets the nozzles push,
    /// and the regulator's pressure must push at sea level.
    fn check_reach(&self, table: &PressureAirTable) -> Result<(), String> {
        let rows = self.curve.rows();
        let (first, last) = (rows[0], rows[rows.len() - 1]);
        if last.density_kg_m3 < self.full_density_kg_m3 * (1.0 - FULL_DENSITY_SLACK) {
            return Err("curve must reach the density of a full tank".to_string());
        }
        if self.regulator_pressure_pa > last.pressure_pa {
            return Err("regulator_pressure_pa must not be above a full tank's".to_string());
        }
        let sea_level_floor_pa = table.sea_level_pressure_pa * self.lowest_pressure_ratio;
        if self.regulator_pressure_pa <= sea_level_floor_pa {
            return Err("regulator_pressure_pa is too low to push at sea level".to_string());
        }
        let top_floor_pa =
            self.atmosphere.pressure_pa(self.atmosphere.top_m) * self.lowest_pressure_ratio;
        if first.pressure_pa > top_floor_pa {
            return Err("curve must start below the pressure that empties the tank".to_string());
        }
        Ok(())
    }
}

/// Every single number is finite and in its range.
fn check_numbers(table: &PressureAirTable) -> Result<(), String> {
    let positive = [
        ("tank_volume_m3", table.tank_volume_m3),
        ("tank_fill_kg", table.tank_fill_kg),
        ("regulator_pressure_pa", table.regulator_pressure_pa),
        ("nozzle_exit_pressure_pa", table.nozzle_exit_pressure_pa),
        (
            "nitrogen_gas_constant_j_per_kg_k",
            table.nitrogen_gas_constant_j_per_kg_k,
        ),
        ("sea_level_pressure_pa", table.sea_level_pressure_pa),
        ("sea_level_temperature_k", table.sea_level_temperature_k),
        ("lapse_rate_k_per_m", table.lapse_rate_k_per_m),
        ("troposphere_top_m", table.troposphere_top_m),
        (
            "air_gas_constant_j_per_kg_k",
            table.air_gas_constant_j_per_kg_k,
        ),
        ("standard_gravity_m_s2", table.standard_gravity_m_s2),
    ];
    for (name, value) in positive {
        if !(value.is_finite() && value > 0.0) {
            return Err(format!("{name} must be a finite number above zero"));
        }
    }
    if !table.tank_centre_m.iter().all(|value| value.is_finite()) {
        return Err("tank_centre_m must hold finite numbers".to_string());
    }
    if !(table.heat_capacity_ratio.is_finite() && table.heat_capacity_ratio > 1.0) {
        return Err("heat_capacity_ratio must be above 1".to_string());
    }
    if table.nozzle_exit_pressure_pa >= table.regulator_pressure_pa {
        return Err("nozzle_exit_pressure_pa must be below regulator_pressure_pa".to_string());
    }
    if table.lapse_rate_k_per_m * table.troposphere_top_m >= table.sea_level_temperature_k {
        return Err("lapse_rate_k_per_m leaves no temperature at troposphere_top_m".to_string());
    }
    Ok(())
}

/// The curve's rows, each above the one before in all three values.
fn read_curve(rows: &[[f32; 3]]) -> Result<PressureCurve, String> {
    let mut points = Vec::with_capacity(rows.len());
    let mut previous = [0.0; 3];
    for row in rows {
        if !row
            .iter()
            .zip(previous)
            .all(|(value, last)| value.is_finite() && *value > last)
        {
            return Err("curve rows must be positive and rise in all three values".to_string());
        }
        previous = *row;
        points.push(CurvePoint {
            density_kg_m3: row[0],
            pressure_pa: row[1],
            temperature_k: row[2],
        });
    }
    PressureCurve::new(&points).ok_or_else(|| format!("curve must have 2 to {CURVE_CAPACITY} rows"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::modes::{ModesConfig, ModesConfigError};

    pub(crate) const REPORTED_MODES_TOML: &str =
        include_str!("../../../configs/modes_reported.toml");
    pub(crate) const PRESSURE_AIR_TOML: &str = include_str!("../../../configs/pressure_air.toml");

    fn modes_with(from: &str, to: &str) -> Result<ModesConfig, ModesConfigError> {
        let table = PRESSURE_AIR_TOML.replacen(from, to, 1);
        assert_ne!(
            table, PRESSURE_AIR_TOML,
            "the config no longer holds {from}"
        );
        ModesConfig::from_toml_str(&format!("{REPORTED_MODES_TOML}\n{table}"))
    }

    fn model() -> PressureAir {
        modes_with("# The second", "# The second ")
            .unwrap()
            .realistic
            .pressure_air
            .unwrap()
    }

    // Worked by hand with g = 1.4, regulator 3.5 MPa, exit 101325 Pa:
    //   exit Mach^2 = 5 (34.543^(2/7) - 1) = 8.753, area ratio = 4.071
    //   vacuum thrust coefficient = 1.4450 + 4.071 / 34.543 = 1.5629
    //   flow coefficient = sqrt(1.4) / 1.2^3 = 0.68473
    // Full tank at sea level: characteristic speed = sqrt(296.8 × 293.15) / 0.68473
    //   = 430.8 m/s, thrust coefficient 1.5629 - 4.071 × 101325 / 3.5e6 = 1.4450,
    //   so the exhaust leaves at 622.5 m/s and 80 kN of nozzles pass 128.5 kg/s.
    #[test]
    fn a_full_tank_at_sea_level_gives_full_thrust_and_the_hand_worked_flow() {
        let flow = model().nozzle_flow(1.0, 0.0);

        assert_eq!(flow.gate, 1.0);
        assert!((flow.exhaust_speed_m_s - 622.5).abs() < 0.5, "{flow:?}");
        assert!((80_000.0 / flow.exhaust_speed_m_s - 128.5).abs() < 0.1);
    }

    // At 40 kg of 250 the density is 66.667 kg/m3, between the rows at 51.209 (1.15185 MPa,
    // 105.98 K) and 69.097 (1.59729 MPa, 111.50 K): 1.5367 MPa and 110.75 K. The regulator
    // is wide open: thrust (1.5367e6 × 1.5629 - 4.071 × 101325) / 5.0575e6 = 0.3933, and
    // exhaust (1.5629 - 4.071 × 101325 / 1.5367e6) × 264.8 = 342.8 m/s.
    #[test]
    fn below_the_regulator_pressure_thrust_and_exhaust_speed_fall() {
        let flow = model().nozzle_flow(40.0 / 250.0, 0.0);

        assert!((flow.gate - 0.3933).abs() < 2e-3, "{flow:?}");
        assert!((flow.exhaust_speed_m_s - 342.8).abs() < 1.5, "{flow:?}");
    }

    // The 1976 standard atmosphere's Table I: 898.76 mb at 1,000 m, 540.19 mb at 5,000 m and
    // 226.32 mb at 11,000 m.
    #[test]
    fn outside_pressure_follows_the_standard_atmosphere() {
        let atmosphere = model().atmosphere;

        for (height_m, pressure_pa) in [
            (0.0, 101_325.0),
            (1_000.0, 89_875.0),
            (5_000.0, 54_019.0),
            (11_000.0, 22_632.0),
            (20_000.0, 22_632.0),
        ] {
            let found_pa = atmosphere.pressure_pa(height_m);
            assert!(
                (found_pa - pressure_pa).abs() < 10.0,
                "{height_m}: {found_pa}"
            );
        }
    }

    // 5,000 m: (3.5e6 × 1.5629 - 4.071 × 54019) / (3.5e6 × 1.5629 - 4.071 × 101325).
    #[test]
    fn thinner_air_raises_thrust() {
        let high = model().nozzle_flow(1.0, 5_000.0);

        assert!((high.gate - 1.0381).abs() < 1e-3, "{high:?}");
        assert!(high.exhaust_speed_m_s > model().nozzle_flow(1.0, 0.0).exhaust_speed_m_s);
    }

    // The nozzles stop at 4.071 / 1.5629 = 2.605 outside pressures, 264 kPa at sea level:
    // 2.55 % of the fill or less holds under that.
    #[test]
    fn a_tank_too_low_to_push_gives_nothing() {
        let model = model();

        assert_eq!(model.nozzle_flow(0.0, 0.0), NozzleFlow::EMPTY);
        assert_eq!(model.nozzle_flow(0.03, 0.0), NozzleFlow::EMPTY);
        assert!(model.nozzle_flow(0.04, 0.0).gate > 0.0);
        assert!(model.nozzle_flow(0.03, 5_000.0).gate > 0.0);
    }

    #[test]
    fn thrust_never_jumps_as_the_tank_empties() {
        let model = model();

        for height_m in [0.0, 11_000.0] {
            let mut previous = model.nozzle_flow(0.0, height_m).gate;
            for step in 1..=10_000 {
                let gate = model.nozzle_flow(step as f32 / 10_000.0, height_m).gate;
                assert!(
                    gate >= previous && gate - previous < 0.01,
                    "{step} {height_m}"
                );
                previous = gate;
            }
        }
    }

    // 250 kg at 0.3 m behind a 1,700 kg car: 0.3 × 250 / 1950 = 38.46 mm.
    #[test]
    fn the_gas_moves_the_centre_of_mass_towards_the_tank() {
        let model = model();

        let full = model.centre_of_mass_shift_m([0.0; 3], 1700.0, 250.0);
        assert!((full[0] + 0.038_46).abs() < 1e-5, "{full:?}");
        assert_eq!(
            model.centre_of_mass_shift_m([0.0; 3], 1700.0, 0.0),
            [0.0; 3]
        );
        // A car whose own centre is at the tank's does not move.
        assert_eq!(
            model.centre_of_mass_shift_m([-0.3, 0.0, 0.0], 1700.0, 250.0),
            [0.0; 3]
        );
    }

    #[test]
    fn a_curve_holds_two_rows_to_its_capacity() {
        let rows = [CurvePoint::default(); CURVE_CAPACITY + 1];

        assert_eq!(PressureCurve::new(&rows[..1]), None);
        assert_eq!(PressureCurve::new(&rows), None);
        for count in [2, CURVE_CAPACITY] {
            let curve = PressureCurve::new(&rows[..count]).unwrap();
            assert_eq!(curve.rows().len(), count);
        }
    }

    #[test]
    fn a_bad_value_is_refused_by_name() {
        for (from, to, named) in [
            (
                "tank_centre_m = [-0.3, 0.0, 0.0]",
                "tank_centre_m = [inf, 0.0, 0.0]",
                "tank_centre_m",
            ),
            (
                "tank_volume_m3 = 0.6",
                "tank_volume_m3 = 0.0",
                "tank_volume_m3",
            ),
            (
                "heat_capacity_ratio = 1.4",
                "heat_capacity_ratio = 1.0",
                "heat_capacity_ratio",
            ),
            (
                "regulator_pressure_pa = 3500000.0",
                "regulator_pressure_pa = 150000.0",
                "regulator_pressure_pa",
            ),
            (
                "nozzle_exit_pressure_pa = 101325.0",
                "nozzle_exit_pressure_pa = 4000000.0",
                "nozzle_exit_pressure_pa",
            ),
            (
                "lapse_rate_k_per_m = 0.0065",
                "lapse_rate_k_per_m = 0.03",
                "lapse_rate_k_per_m",
            ),
            (
                "[2.607, 38622.0, 70.00],",
                "[9.0, 38622.0, 70.00],",
                "curve",
            ),
            ("[416.667, 49247600.0, 293.15],", "", "curve"),
            (
                "tank_fill_kg = 250.0",
                "tank_fill_kgs = 250.0",
                "tank_fill_kgs",
            ),
        ] {
            let error = modes_with(from, to).unwrap_err().to_string();
            assert!(error.contains(named), "{to}: {error}");
        }
    }
}

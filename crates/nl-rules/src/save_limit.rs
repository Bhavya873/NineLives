//! The physical limit that rules a start out, whatever the thrusters do.
//!
//! A car in the air sheds angular momentum no faster than the torque on it. The thrusters
//! also give no more than the air in their tank can push; air drag uses no air. A start is
//! impossible only if
//!
//! ```text
//! |I·w0| − I_max·w_land  >  min(t_thr · T, r_max · v_e · m_air) + t_drag · T
//! ```
//!
//! so it still spins faster than any landing allows when it reaches the ground. Where
//! crossing a finish line in the air also counts, the line must be out of reach as well.
//! Every term is taken on the generous side (docs/EXPERIMENTS.md, "Which bad starts can
//! be saved").

use crate::conventions::{GRAVITY_M_S2, NOZZLE_COUNT};
use crate::math::Vector;
use crate::modes::ModeParams;
use crate::thrusters::nozzle_force_and_torque_at_full_throttle;
use crate::vehicle_config::{NozzleConfig, VehicleConfig};

/// What bounds how fast one car, in one mode, can stop spinning.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CarLimits {
    pub mass_kg: f64,
    /// About the body axes: roll, yaw, pitch.
    pub inertia_kg_m2: [f64; 3],
    /// The largest torque of any open and shut nozzles.
    pub max_thruster_torque_n_m: f64,
    /// The most torque air drag can add; it lasts however much air is left.
    pub max_drag_torque_n_m: f64,
    /// The longest lever of any one nozzle about the centre of mass.
    pub max_lever_m: f64,
    pub exhaust_speed_m_s: f64,
    pub unlimited_air: bool,
    /// The fastest spin a car can touch down with and not crash.
    pub landing_spin_rad_s: f64,
    /// Where the centre of mass is when the car lies flat on the ground.
    pub touch_height_m: f64,
    pub drag_per_m: f64,
    /// The fastest the car is taken to move through the air.
    pub top_speed_m_s: f64,
}

/// A car at the moment its thrusters can first act, with no more pushes to come.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct AirState {
    /// The size of its angular momentum.
    pub momentum_n_m_s: f64,
    pub height_m: f64,
    pub vertical_speed_m_s: f64,
    pub air_kg: f64,
    pub time_left_s: f64,
    /// How far ahead a finish line is that counts when crossed in the air; None where
    /// success needs a landing.
    pub finish_ahead_m: Option<f64>,
}

impl CarLimits {
    /// The limits of `vehicle` under `mode`.
    pub fn of(vehicle: &VehicleConfig, mode: &ModeParams) -> CarLimits {
        let chassis = &vehicle.chassis;
        let centre = Vector::from_array(chassis.center_of_mass_offset_m);
        let scale = f64::from(mode.thrust_scale);
        let about_centre: [NozzleConfig; NOZZLE_COUNT] = std::array::from_fn(|index| {
            let mut nozzle = vehicle.thrusters.nozzles[index].clone();
            nozzle.position_m = (Vector::from_array(nozzle.position_m) - centre).to_array();
            nozzle
        });
        let torques = about_centre.each_ref().map(|nozzle| {
            let (_, torque) = nozzle_force_and_torque_at_full_throttle(nozzle);
            torque.to_array().map(|value| f64::from(value) * scale)
        });
        let max_lever_m = about_centre
            .iter()
            .map(|nozzle| {
                let position = Vector::from_array(nozzle.position_m);
                f64::from(
                    position
                        .cross(Vector::from_array(nozzle.direction))
                        .length(),
                )
            })
            .fold(0.0, f64::max);

        let drag = &vehicle.air_drag;
        let mass_kg = f64::from(chassis.dry_mass_kg);
        let largest_area = drag.drag_area_m2.into_iter().fold(0.0, f32::max);
        let drag_n_per_m2_s2 = 0.5 * f64::from(drag.air_density_kg_m3) * f64::from(largest_area);
        let top_speed_m_s = f64::from(vehicle.drive.boost_max_speed_m_s);
        let drag_lever_m =
            f64::from((Vector::from_array(drag.center_of_pressure_offset_m) - centre).length());
        let half_height_m = f64::from(chassis.half_extents_m[1]);
        CarLimits {
            mass_kg,
            inertia_kg_m2: chassis.inertia_kg_m2.map(f64::from),
            max_thruster_torque_n_m: largest_combined(&torques),
            max_drag_torque_n_m: drag_lever_m * drag_n_per_m2_s2 * top_speed_m_s * top_speed_m_s,
            max_lever_m,
            exhaust_speed_m_s: f64::from(vehicle.thrusters.exhaust_speed_m_s),
            unlimited_air: mode.unlimited_air,
            landing_spin_rad_s: f64::from(vehicle.events.crash_impact_speed_m_s) / half_height_m,
            touch_height_m: half_height_m,
            drag_per_m: drag_n_per_m2_s2 / mass_kg,
            top_speed_m_s,
        }
    }

    pub fn largest_inertia_kg_m2(&self) -> f64 {
        self.inertia_kg_m2.into_iter().fold(0.0, f64::max)
    }

    /// The size of the angular momentum of a spin about the body axes.
    pub fn momentum_n_m_s(&self, spin_body_rad_s: [f64; 3]) -> f64 {
        length(std::array::from_fn(|axis| {
            self.inertia_kg_m2[axis] * spin_body_rad_s[axis]
        }))
    }

    /// The longest the car can stay off the ground: all its air pushes it up at once, it
    /// rises without drag and falls against the largest drag. Never more than the time left.
    pub fn time_to_ground_s(&self, state: &AirState) -> f64 {
        if self.unlimited_air {
            return state.time_left_s;
        }
        let gravity = f64::from(GRAVITY_M_S2);
        let boost_m_s = self.exhaust_speed_m_s * state.air_kg / self.mass_kg;
        let speed = (state.vertical_speed_m_s + boost_m_s).max(0.0);
        let rise_s = speed / gravity;
        let apex_m = state.height_m + speed * speed / (2.0 * gravity);
        let drop_m = (apex_m - self.touch_height_m).max(0.0);
        // Fall from rest with quadratic drag: h = ln(cosh(t·sqrt(g·k))) / k, solved for t.
        let exponent = self.drag_per_m * drop_m;
        // acosh(e^x) = x + ln(1 + sqrt(1 - e^(-2x))), which does not overflow for a high apex.
        let fall_s = (exponent + libm::log1p(libm::sqrt(-libm::expm1(-2.0 * exponent))))
            / libm::sqrt(gravity * self.drag_per_m);
        (rise_s + fall_s).min(state.time_left_s)
    }

    /// True if no thruster commands can slow the spin enough before the ground, and no
    /// finish line can be crossed in the air before then.
    pub fn is_impossible(&self, state: &AirState) -> bool {
        let excess = state.momentum_n_m_s - self.largest_inertia_kg_m2() * self.landing_spin_rad_s;
        let aloft_s = self.time_to_ground_s(state);
        let mut of_the_thrusters = self.max_thruster_torque_n_m * aloft_s;
        if !self.unlimited_air {
            let of_the_air = self.max_lever_m * self.exhaust_speed_m_s * state.air_kg;
            of_the_thrusters = of_the_thrusters.min(of_the_air);
        }
        let spins_too_fast = excess > of_the_thrusters + self.max_drag_torque_n_m * aloft_s;
        spins_too_fast
            && state
                .finish_ahead_m
                .is_none_or(|ahead_m| aloft_s * self.top_speed_m_s < ahead_m)
    }
}

fn length(vector: [f64; 3]) -> f64 {
    libm::sqrt(vector.iter().map(|value| value * value).sum())
}

/// The largest length of the sum of any subset of `torques`.
fn largest_combined(torques: &[[f64; 3]; NOZZLE_COUNT]) -> f64 {
    (0..1_u32 << NOZZLE_COUNT)
        .map(|open| {
            let mut sum = [0.0; 3];
            for (index, torque) in torques.iter().enumerate() {
                if open & (1 << index) != 0 {
                    for axis in 0..3 {
                        sum[axis] += torque[axis];
                    }
                }
            }
            length(sum)
        })
        .fold(0.0, f64::max)
}

#[cfg(test)]
mod tests {
    // Test setup may panic; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]

    use super::*;
    use crate::modes::{DEFAULT_MODES_TOML, ModesConfig};
    use crate::vehicle_config::DEFAULT_VEHICLE_TOML;

    /// A made-up car with round numbers: allowed momentum 2000 × 5 = 10,000, the air's
    /// angular impulse 2 m × 500 m/s = 1,000 per kg, and the thrusters' torque 10,000 per
    /// second. Drag is left out here and added by the tests of it.
    const CAR: CarLimits = CarLimits {
        mass_kg: 1000.0,
        inertia_kg_m2: [1000.0, 2000.0, 2000.0],
        max_thruster_torque_n_m: 10_000.0,
        max_drag_torque_n_m: 0.0,
        max_lever_m: 2.0,
        exhaust_speed_m_s: 500.0,
        unlimited_air: false,
        landing_spin_rad_s: 5.0,
        touch_height_m: 0.45,
        drag_per_m: 1e-9,
        top_speed_m_s: 100.0,
    };

    /// 20,000 N·m·s, so 10,000 must go. It is 100 m up.
    const SPINNING: AirState = AirState {
        momentum_n_m_s: 20_000.0,
        height_m: 100.0,
        vertical_speed_m_s: 0.0,
        air_kg: 20.0,
        time_left_s: 10.0,
        finish_ahead_m: None,
    };

    #[test]
    fn the_air_rules_a_start_out_just_below_what_it_takes() {
        // The air gives 1,000 per kg: 9.9 kg is 100 short of the 10,000, 10.1 kg is not.
        for (air_kg, impossible) in [(9.9, true), (10.1, false)] {
            let state = AirState { air_kg, ..SPINNING };
            assert_eq!(CAR.is_impossible(&state), impossible, "{air_kg}");
        }
    }

    #[test]
    fn the_torque_rules_a_start_out_just_below_what_it_takes() {
        for (time_left_s, impossible) in [(0.99, true), (1.01, false)] {
            let state = AirState {
                time_left_s,
                ..SPINNING
            };
            assert_eq!(CAR.is_impossible(&state), impossible, "{time_left_s}");
        }
    }

    #[test]
    fn drag_takes_spin_out_besides_the_air() {
        let car = CarLimits {
            max_drag_torque_n_m: 500.0,
            ..CAR
        };
        // In 4 s drag takes 2,000, so the air need only give 8,000: 8 kg. While the torque
        // binds, both add: 10,500 per second.
        for (air_kg, time_left_s, impossible) in [
            (7.9, 4.0, true),
            (8.1, 4.0, false),
            (20.0, 0.95, true),
            (20.0, 0.96, false),
        ] {
            let state = AirState {
                air_kg,
                time_left_s,
                ..SPINNING
            };
            assert_eq!(
                car.is_impossible(&state),
                impossible,
                "{air_kg} {time_left_s}"
            );
        }
    }

    #[test]
    fn drag_alone_can_save_a_car_with_an_empty_tank() {
        let empty = AirState {
            air_kg: 0.0,
            time_left_s: 4.0,
            ..SPINNING
        };
        // 3,000 × 4 = 12,000, more than the 10,000 that must go.
        let car = CarLimits {
            max_drag_torque_n_m: 3000.0,
            ..CAR
        };

        assert!(!car.is_impossible(&empty));
        assert!(CAR.is_impossible(&empty));
    }

    #[test]
    fn with_unlimited_air_only_the_time_can_rule_a_start_out() {
        let car = CarLimits {
            unlimited_air: true,
            ..CAR
        };
        let empty = AirState {
            air_kg: 0.0,
            ..SPINNING
        };

        assert!(!car.is_impossible(&empty));
        assert!(car.is_impossible(&AirState {
            time_left_s: 0.99,
            ..empty
        }));
    }

    #[test]
    fn a_finish_within_reach_in_the_air_keeps_a_spinning_start_possible() {
        // 0.99 s left at 100 m/s reaches 99 m.
        let state = AirState {
            time_left_s: 0.99,
            ..SPINNING
        };
        for (ahead_m, impossible) in [(99.1, true), (98.9, false)] {
            let state = AirState {
                finish_ahead_m: Some(ahead_m),
                ..state
            };
            assert_eq!(CAR.is_impossible(&state), impossible, "{ahead_m}");
        }
    }

    #[test]
    fn the_time_to_the_ground_worked_by_hand() {
        // 19.62 m above the touch height with no air: a plain fall of sqrt(2 × 19.62 / 9.81).
        let state = AirState {
            height_m: 20.07,
            air_kg: 0.0,
            ..SPINNING
        };
        assert!((CAR.time_to_ground_s(&state) - 2.0).abs() < 2e-4);
        // 19.62 kg of air is 9.81 m/s upwards at once: 1 s up, 4.905 m higher, then
        // sqrt(2 × 24.525 / 9.81) = sqrt(5) s down.
        let state = AirState {
            air_kg: 19.62,
            ..state
        };
        assert!((CAR.time_to_ground_s(&state) - (1.0 + 5.0_f64.sqrt())).abs() < 3e-4);
        let state = AirState {
            time_left_s: 1.5,
            ..state
        };
        assert_eq!(CAR.time_to_ground_s(&state), 1.5);
    }

    #[test]
    fn drag_lengthens_the_fall() {
        let state = AirState {
            air_kg: 0.0,
            time_left_s: 30.0,
            ..SPINNING
        };
        let dragged = CarLimits {
            drag_per_m: 0.01,
            ..CAR
        };

        assert!(dragged.time_to_ground_s(&state) > CAR.time_to_ground_s(&state));
    }

    #[test]
    fn the_repo_cars_limits_come_from_its_configs() {
        let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap();
        let modes = ModesConfig::from_toml_str(DEFAULT_MODES_TOML).unwrap();

        let car = CarLimits::of(&vehicle, &modes.realistic);

        // At least the two left lift nozzles: 2 × 12 kN × 0.85 m.
        assert!(car.max_thruster_torque_n_m > 20_400.0);
        // 0.5 × 1.2 × 8 m² × 110² m/s, 0.316 m from the centre of mass.
        assert!((car.max_drag_torque_n_m - 18_367.0).abs() < 1.0);
        // The lift nozzles: 0.85 m to the side and 1.6 m forward.
        assert!((car.max_lever_m - 1.8118).abs() < 1e-3);
        // 6 m/s of body impact over the 0.45 m half height.
        assert!((car.landing_spin_rad_s - 13.333).abs() < 1e-3);
        assert!(CarLimits::of(&vehicle, &modes.arcade).unlimited_air);
    }

    #[test]
    fn momentum_weighs_each_axis_by_its_own_inertia() {
        // 1000 × 3 and 2000 × 2 at right angles.
        assert_eq!(CAR.momentum_n_m_s([3.0, 2.0, 0.0]), 5000.0);
    }
}

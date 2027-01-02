//! What the physical limit of `save_limit` says of a stage G scenario, before anything
//! flies. Training, eval and recording leave out the impossible ones.
//!
//! The limit speaks only for a car that rolls onto its one plate with its thrusters
//! locked and is thrown into the air: no wind, shoves, stuck nozzle or spinning start,
//! and a course of that plate and the finish. Every bound favours the car.

use crate::course::{CourseSpec, PieceSpec};
use crate::course_build::{KICK_PLATE_LENGTH_M, LANE_WIDTH_M};
use crate::math::Vector;
use crate::modes::ModeParams;
use crate::save_limit::{AirState, CarLimits};
use crate::scenario::Scenario;
use crate::vehicle_config::{InterlockConfig, VehicleConfig};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ScenarioVerdict {
    /// No thruster commands can save the car.
    Impossible,
    /// The limit does not hold here, so it says nothing.
    Unknown,
    /// The limit holds and does not rule the scenario out.
    NotRuledOut,
}

impl ScenarioVerdict {
    pub fn name(self) -> &'static str {
        match self {
            ScenarioVerdict::Impossible => "impossible",
            ScenarioVerdict::Unknown => "unknown",
            ScenarioVerdict::NotRuledOut => "not_ruled_out",
        }
    }
}

/// The one push of a scenario's course, and the finish line after it.
struct Plate {
    position_m: [f32; 3],
    yaw_rad: f32,
    impulse_n_s: [f32; 3],
    angular_n_m_s: [f32; 3],
    finish_m: [f32; 3],
}

impl Plate {
    /// None unless the course is one kick or flip plate and then the finish.
    fn only(course: &CourseSpec) -> Option<Plate> {
        let [
            PieceSpec::KickPlate {
                pos,
                yaw,
                impulse,
                angular,
            },
            PieceSpec::Finish { pos: finish, .. },
        ] = course.pieces.as_slice()
        else {
            return None;
        };
        Some(Plate {
            position_m: *pos,
            yaw_rad: yaw.to_radians(),
            impulse_n_s: *impulse,
            angular_n_m_s: *angular,
            finish_m: *finish,
        })
    }

    /// `vector`'s parts along the plate's heading and to its right.
    fn along_and_across(&self, [x, _, z]: [f32; 3]) -> (f32, f32) {
        let (sin, cos) = (libm::sinf(self.yaw_rad), libm::cosf(self.yaw_rad));
        (x * cos - z * sin, x * sin + z * cos)
    }

    fn relative_to_plate(&self, point: [f32; 3]) -> (f32, f32) {
        self.along_and_across(std::array::from_fn(|axis| {
            point[axis] - self.position_m[axis]
        }))
    }
}

/// What the limit says of `scenario`, flown by the plain `vehicle` and `mode` of its car.
pub fn judge_scenario(
    scenario: &Scenario,
    vehicle: &VehicleConfig,
    mode: ModeParams,
) -> ScenarioVerdict {
    let car = scenario.car_values.variation(vehicle, mode);
    let lock = &car.vehicle.thrusters.interlock;
    let calm = scenario.wind.mean_speed_m_s == 0.0 && scenario.wind.gust_std_m_s == 0.0;
    let Some(plate) = Plate::only(&scenario.course) else {
        return ScenarioVerdict::Unknown;
    };
    let limit_holds = calm
        && scenario.shoves.is_empty()
        && car.stuck_nozzle.is_none()
        && car.mode.pressure_air.is_none()
        && rolls_onto(scenario, &plate, lock);
    let thrown_m_s = plate.impulse_n_s[1] / car.vehicle.chassis.dry_mass_kg;
    // A car the plate does not throw clear keeps its wheels on the ground.
    if !limit_holds || thrown_m_s <= lock.max_vertical_speed_m_s {
        return ScenarioVerdict::Unknown;
    }

    let limits = CarLimits::of(&car.vehicle, &car.mode);
    let push_n_m_s = Vector::from_array(plate.angular_n_m_s).length();
    // The most the car can spin with its thrusters still locked, against the push.
    let brought_n_m_s = limits.largest_inertia_kg_m2() * f64::from(lock.max_spin_rad_s);
    let state = AirState {
        momentum_n_m_s: (f64::from(push_n_m_s) - brought_n_m_s).max(0.0),
        height_m: f64::from(lock.max_height_m),
        vertical_speed_m_s: f64::from(lock.max_vertical_speed_m_s + thrown_m_s),
        // Full, because the tank refills while the car rolls.
        air_kg: f64::from(car.mode.tank_capacity_kg),
        time_left_s: f64::from(scenario.time_limit_s),
        finish_ahead_m: None,
    };
    if !limits.is_impossible(&state) {
        return ScenarioVerdict::NotRuledOut;
    }
    let (finish_along_m, _) = plate.relative_to_plate(plate.finish_m);
    let in_reach = AirState {
        finish_ahead_m: Some(f64::from(finish_along_m - KICK_PLATE_LENGTH_M)),
        ..state
    };
    if limits.is_impossible(&in_reach) {
        ScenarioVerdict::Impossible
    } else {
        // The car may cross the finish before it comes down.
        ScenarioVerdict::Unknown
    }
}

/// Whether the car starts level, not spinning and low enough for its thrusters to be
/// locked, and rolls onto the plate.
fn rolls_onto(scenario: &Scenario, plate: &Plate, lock: &InterlockConfig) -> bool {
    let start = &scenario.start;
    let [tilt_x, _, tilt_z, _] = start.rotation_xyzw;
    let steady = tilt_x == 0.0
        && tilt_z == 0.0
        && start.spin_rad_s == [0.0; 3]
        && start.velocity_m_s[1] == 0.0
        && start.position_m[1] <= lock.max_height_m;
    let (along_m, across_m) = plate.relative_to_plate(start.position_m);
    let (forward_m_s, sideways_m_s) = plate.along_and_across(start.velocity_m_s);
    if !(steady && along_m < 0.0 && forward_m_s > 0.0) {
        return false;
    }
    // Where it arrives if it holds its heading; the driver only steers it back to the line.
    let arrives_across_m = across_m - sideways_m_s / forward_m_s * along_m;
    across_m.abs().max(arrives_across_m.abs()) <= LANE_WIDTH_M / 2.0
}

#[cfg(test)]
mod tests {
    // Test setup may panic; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]

    use super::*;
    use crate::modes::{DEFAULT_MODES_TOML, ModesConfig};
    use crate::outside_forces::{Shove, Trigger};
    use crate::randomization::EpisodeVariation;
    use crate::scenario_gen::generate_scenario;
    use crate::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig};
    use crate::vehicle_config::DEFAULT_VEHICLE_TOML;

    const SEED: u64 = 20_000_000;

    fn car() -> (VehicleConfig, ModeParams) {
        let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap();
        let modes = ModesConfig::from_toml_str(DEFAULT_MODES_TOML).unwrap();
        (vehicle, modes.realistic)
    }

    /// One kick plate that throws the car up with `up_n_s` and rolls it with `roll_n_m_s`,
    /// with the finish `run_out_m` past it. `extra` is more catalogue text.
    fn planted(up_n_s: f32, roll_n_m_s: f32, run_out_m: f32, extra: &str) -> Scenario {
        let catalogue = format!(
            r#"
version = 1
[generator]
difficulty = 1.0
start_height_m = 0.7
run_up_m = 33.0
half_width_m = 40.0
speed_m_s = [20.0, 20.0]
min_time_limit_s = 10.0

[conditions]

[kick_plate]
name = "Kick plate"
text = "Planted."
enabled = true
chance = 1.0
top_speed_m_s = 28.0
top_speed_provisional = true
top_speed_source = "planted"
card = "test"
run_out_m = {run_out_m:?}

[kick_plate.variations.hard]
name = "Hard"
enabled = true
chance = 1.0
pieces = [{{ kind = "kick_plate", side = "right", sizes = {{ impulse_up_n_s = [{up_n_s:?}, {up_n_s:?}], angular_roll_n_m_s = [{roll_n_m_s:?}, {roll_n_m_s:?}] }} }}]
{extra}"#
        );
        let scenarios = ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML)
            .unwrap()
            .with_obstacles_toml(&catalogue)
            .unwrap();
        let (vehicle, mode) = car();
        let variation = EpisodeVariation::none(&vehicle, mode);
        generate_scenario(&variation, &scenarios, SEED).unwrap()
    }

    fn judged(scenario: &Scenario) -> ScenarioVerdict {
        let (vehicle, mode) = car();
        judge_scenario(scenario, &vehicle, mode)
    }

    // The limit for this car, a 6,000 N·s plate and a full 260 kg tank, by hand:
    // the car may keep 3250 × 13.33 = 43,333 and bring 3250 × 2.5 = 8,125 against the
    // push; the air gives 1.8118 × 600 × 260 = 282,640; it climbs at 3 + 3.33 + 86.67 m/s,
    // stays up 9.48 + 11.41 = 20.89 s, and drag takes 18,367 × 20.89 = 383,700.
    // Together: 717,800 N·m·s, and 110 m/s × 20.89 s = 2,298 m of flight.
    const UP_N_S: f32 = 6000.0;
    const FAR_M: f32 = 3000.0;

    #[test]
    fn a_push_just_past_what_the_car_can_shed_is_impossible() {
        for (roll_n_m_s, verdict) in [
            (710_000.0, ScenarioVerdict::NotRuledOut),
            (726_000.0, ScenarioVerdict::Impossible),
        ] {
            let scenario = planted(UP_N_S, roll_n_m_s, FAR_M, "");
            assert_eq!(judged(&scenario), verdict, "{roll_n_m_s}");
        }
    }

    #[test]
    fn a_finish_the_car_could_reach_in_the_air_is_unknown() {
        for (run_out_m, verdict) in [
            (2250.0, ScenarioVerdict::Unknown),
            (2350.0, ScenarioVerdict::Impossible),
        ] {
            let scenario = planted(UP_N_S, 900_000.0, run_out_m, "");
            assert_eq!(judged(&scenario), verdict, "{run_out_m}");
        }
    }

    #[test]
    fn a_condition_that_breaks_the_limit_is_unknown_never_impossible() {
        let conditions = [
            ("wind", "sizes = { strength = [1.0, 1.0] }"),
            ("stuck_nozzle", ""),
            (
                "spinning",
                "sizes = { run_up_m = [5.0, 5.0], spin_rad_s = [0.5, 0.5], tilt_deg = [5.0, 5.0] }",
            ),
        ];
        for (name, sizes) in conditions {
            let extra = format!(
                "[conditions.{name}]\nname = \"{name}\"\ntext = \"Planted.\"\nenabled = true\n\
                 chance = 1.0\n{sizes}"
            );
            let scenario = planted(UP_N_S, 900_000.0, FAR_M, &extra);

            assert_eq!(scenario.conditions, [name]);
            assert_eq!(judged(&scenario), ScenarioVerdict::Unknown, "{name}");
        }
    }

    #[test]
    fn a_shove_is_unknown() {
        let mut scenario = planted(UP_N_S, 900_000.0, FAR_M, "");
        scenario.shoves.push(Shove {
            trigger: Trigger::AtStep(10),
            point_m: Vector::ZERO,
            impulse_n_s: Vector::X,
            angular_limit_n_m_s: 100.0,
        });

        assert_eq!(judged(&scenario), ScenarioVerdict::Unknown);
    }

    #[test]
    fn a_plate_that_does_not_throw_the_car_clear_is_unknown() {
        // 1800 kg rises at 3 m/s or less from 5,400 N·s.
        let scenario = planted(5300.0, 900_000.0, FAR_M, "");

        assert_eq!(judged(&scenario), ScenarioVerdict::Unknown);
    }

    #[test]
    fn a_car_that_would_miss_the_plate_is_unknown() {
        let mut scenario = planted(UP_N_S, 900_000.0, FAR_M, "");
        scenario.start.position_m[2] = 9.0;

        assert_eq!(judged(&scenario), ScenarioVerdict::Unknown);
    }

    #[test]
    fn a_course_of_more_than_one_push_is_unknown() {
        let mut scenario = planted(UP_N_S, 900_000.0, FAR_M, "");
        let plate = scenario.course.pieces[0].clone();
        scenario.course.pieces.insert(1, plate);

        assert_eq!(judged(&scenario), ScenarioVerdict::Unknown);
    }
}

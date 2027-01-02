//! A stage G scenario: everything one episode starts from, as a plain value and as its
//! saved file. `scenario_gen` draws one from a seed; a file holds one whole, so it flies
//! again with no generator and after the catalogue changes. Both routes start the episode
//! the same way (`Episode::from_scenario`).
//!
//! A file can be written by hand, so every value is checked and every error names the
//! field to fix.

use std::ops::Range;

use serde::Serialize;
use serde::de::DeserializeOwned;
use serde_json::{Map, Value, json};

use crate::conventions::{NOZZLE_NAMES, PHYSICS_HZ};
use crate::course::{CourseSpec, PieceSpec};
use crate::math::Vector;
use crate::outside_forces::{Shove, Trigger};
use crate::randomization::{CarValues, MAX_DELAY_CONTROL_STEPS};

/// The only scenario file version this build reads.
const SCENARIO_VERSION: u64 = 1;
/// The longest time limit a scenario may set, in s, so a file cannot fly for ever.
const MAX_TIME_LIMIT_S: f32 = 600.0;
/// Most points a driver's line may have, and most shoves; guards against huge files.
const MAX_LINE_POINTS: usize = 200;
const MAX_SHOVES: usize = 20;
/// The seeds training may use.
pub const TRAINING_SEEDS: Range<u64> = 10_000_000..20_000_000;
/// The seeds validation may use. Higher seeds are kept for the exam.
pub const VALIDATION_SEEDS: Range<u64> = 20_000_000..30_000_000;

/// The units every scenario file is in; a file states them and may not change them.
fn units() -> [(&'static str, String); 8] {
    // A shove's `at_step` counts physics steps.
    let time = format!("s, and steps of 1/{PHYSICS_HZ} s");
    [
        ("length", "m".to_string()),
        ("speed", "m/s".to_string()),
        ("angle", "rad, and deg in the course and car".to_string()),
        ("spin", "rad/s".to_string()),
        ("time", time),
        ("mass", "kg".to_string()),
        ("impulse", "N·s".to_string()),
        ("angular_impulse", "N·m·s".to_string()),
    ]
}

/// Refuses a seed outside the training and validation blocks.
pub fn check_scenario_seed(seed: u64) -> Result<(), String> {
    if seed >= VALIDATION_SEEDS.end {
        return Err(format!(
            "seed {seed} is kept for the exam: scenario seeds end at {}",
            VALIDATION_SEEDS.end - 1
        ));
    }
    if seed < TRAINING_SEEDS.start {
        return Err(format!(
            "seed {seed} is an older test seed: scenario seeds are {} to {} for training \
             and {} to {} for validation",
            TRAINING_SEEDS.start,
            TRAINING_SEEDS.end - 1,
            VALIDATION_SEEDS.start,
            VALIDATION_SEEDS.end - 1
        ));
    }
    Ok(())
}

/// The training seed that a trainer's 64-bit draw stands for.
pub fn training_seed(drawn: u64) -> u64 {
    TRAINING_SEEDS.start + drawn % (TRAINING_SEEDS.end - TRAINING_SEEDS.start)
}

/// The training seed after `seed`, going back to the first after the last.
pub fn next_training_seed(seed: u64) -> u64 {
    training_seed(seed - TRAINING_SEEDS.start + 1)
}

/// Where the car starts.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct ScenarioStart {
    /// The car's centre, in m.
    pub position_m: [f32; 3],
    /// Its attitude as a quaternion (x, y, z, w).
    pub rotation_xyzw: [f32; 4],
    pub velocity_m_s: [f32; 3],
    pub spin_rad_s: [f32; 3],
    /// Air in the tank.
    pub air_kg: f32,
}

/// What the driver bot does: follow a line of ground points (x, z) at a speed.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ScenarioDriver {
    pub line_m: Vec<[f32; 2]>,
    pub speed_m_s: f32,
}

/// The wind: its steady speed and gusts, and where it blows towards.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct ScenarioWind {
    pub mean_speed_m_s: f32,
    pub gust_std_m_s: f32,
    pub gust_time_constant_s: f32,
    pub direction_yaw_rad: f32,
}

/// Everything one episode starts from.
#[derive(Debug, Clone, PartialEq)]
pub struct Scenario {
    /// The episode's seed: its gusts, sensor noise and driver wobble come from it.
    pub seed: u64,
    pub obstacle: String,
    pub variation: String,
    /// The conditions mixed in, by name (a label; their effects are in the other fields).
    pub conditions: Vec<String>,
    /// The difficulty it was drawn at (a label).
    pub difficulty: f32,
    /// The fingerprint of the obstacle settings it was drawn with (a label).
    pub settings_hash: String,
    pub course: CourseSpec,
    pub start: ScenarioStart,
    pub driver: ScenarioDriver,
    pub time_limit_s: f32,
    /// The drawn car, ground, delay, sensor noise and stuck nozzle.
    pub car_values: CarValues,
    pub wind: ScenarioWind,
    pub shoves: Vec<Shove>,
}

/// A saved scenario: one, with the car and mode it is flown with.
#[derive(Debug, Clone, PartialEq)]
pub struct ScenarioFile {
    /// The car's name, e.g. "current".
    pub car: String,
    /// "realistic" or "arcade".
    pub mode: String,
    pub scenario: Scenario,
}

/// Why a scenario file was refused.
#[derive(Debug, thiserror::Error)]
pub enum ScenarioError {
    #[error("scenario.json: {0}")]
    Json(#[from] serde_json::Error),

    #[error("scenario.json: {field}: {problem}")]
    Field { field: String, problem: String },
}

fn refuse(field: impl Into<String>, problem: impl Into<String>) -> ScenarioError {
    ScenarioError::Field {
        field: field.into(),
        problem: problem.into(),
    }
}

impl ScenarioFile {
    /// The file's text. `from_json_str` reads it back unchanged.
    pub fn to_json(&self) -> Result<String, ScenarioError> {
        let scenario = &self.scenario;
        let course = scenario
            .course
            .to_json()
            .map_err(|error| refuse("course", error.to_string()))?;
        let units: Map<String, Value> = units()
            .into_iter()
            .map(|(name, unit)| (name.to_string(), json!(unit)))
            .collect();
        let file = FileOut {
            version: SCENARIO_VERSION,
            units,
            car: &self.car,
            mode: &self.mode,
            seed: scenario.seed,
            obstacle: &scenario.obstacle,
            variation: &scenario.variation,
            conditions: &scenario.conditions,
            difficulty: scenario.difficulty,
            settings_hash: &scenario.settings_hash,
            course: serde_json::from_str(&course)?,
            start: &scenario.start,
            driver: &scenario.driver,
            time_limit_s: scenario.time_limit_s,
            car_values: &scenario.car_values,
            wind: &scenario.wind,
            shoves: &scenario.shoves,
        };
        Ok(serde_json::to_string_pretty(&file)?)
    }

    /// Reads and checks the text of a scenario file.
    pub fn from_json_str(text: &str) -> Result<ScenarioFile, ScenarioError> {
        let mut file = Fields::open(serde_json::from_str(text)?, "")?;
        // Checked first, so a newer file is refused for its version.
        let version: u64 = file.take("version")?;
        if version != SCENARIO_VERSION {
            return Err(refuse(
                "version",
                format!("must be {SCENARIO_VERSION}, not {version}"),
            ));
        }
        read_units(file.object("units")?)?;
        let car = file.take("car")?;
        let mode: String = file.take("mode")?;
        if mode != "realistic" && mode != "arcade" {
            return Err(refuse("mode", "must be \"realistic\" or \"arcade\""));
        }
        let scenario = read_scenario(&mut file)?;
        file.finish()?;
        Ok(ScenarioFile {
            car,
            mode,
            scenario,
        })
    }
}

/// The file's top level, in the order it is written.
#[derive(Serialize)]
struct FileOut<'a> {
    version: u64,
    units: Map<String, Value>,
    car: &'a str,
    mode: &'a str,
    seed: u64,
    obstacle: &'a str,
    variation: &'a str,
    conditions: &'a [String],
    difficulty: f32,
    settings_hash: &'a str,
    course: Value,
    start: &'a ScenarioStart,
    driver: &'a ScenarioDriver,
    time_limit_s: f32,
    car_values: &'a CarValues,
    wind: &'a ScenarioWind,
    shoves: &'a [Shove],
}

/// One JSON object being read field by field, so every error can name its field.
struct Fields {
    path: String,
    map: Map<String, Value>,
}

impl Fields {
    fn open(value: Value, path: &str) -> Result<Fields, ScenarioError> {
        let path = path.to_string();
        match value {
            Value::Object(map) => Ok(Fields { path, map }),
            _ => {
                let field = if path.is_empty() { "the file" } else { &path };
                Err(refuse(field, "must be an object"))
            }
        }
    }

    fn name(&self, key: &str) -> String {
        if self.path.is_empty() {
            key.to_string()
        } else {
            format!("{}.{key}", self.path)
        }
    }

    fn value(&mut self, key: &str) -> Result<Value, ScenarioError> {
        self.map
            .remove(key)
            .ok_or_else(|| refuse(self.name(key), "is missing"))
    }

    fn take<T: DeserializeOwned>(&mut self, key: &str) -> Result<T, ScenarioError> {
        let value = self.value(key)?;
        serde_json::from_value(value).map_err(|error| refuse(self.name(key), error.to_string()))
    }

    /// A number, or a fixed list of numbers, that is finite once read as `f32`.
    fn numbers<const N: usize>(&mut self, key: &str) -> Result<[f32; N], ScenarioError>
    where
        [f32; N]: DeserializeOwned,
    {
        let values: [f32; N] = self.take(key)?;
        check_finite(&self.name(key), &values)?;
        Ok(values)
    }

    /// A finite number that passes `rule`.
    fn number(
        &mut self,
        key: &str,
        rule: &str,
        passes: impl Fn(f32) -> bool,
    ) -> Result<f32, ScenarioError> {
        let value: f32 = self.take(key)?;
        if !(value.is_finite() && passes(value)) {
            return Err(refuse(
                self.name(key),
                format!("must be {rule}, not {value}"),
            ));
        }
        Ok(value)
    }

    fn positive(&mut self, key: &str) -> Result<f32, ScenarioError> {
        self.number(key, "above zero", |value| value > 0.0)
    }

    fn not_negative(&mut self, key: &str) -> Result<f32, ScenarioError> {
        self.number(key, "zero or more", |value| value >= 0.0)
    }

    fn object(&mut self, key: &str) -> Result<Fields, ScenarioError> {
        let value = self.value(key)?;
        Fields::open(value, &self.name(key))
    }

    /// Refuses any field not read.
    fn finish(self) -> Result<(), ScenarioError> {
        match self.map.keys().next() {
            Some(key) => Err(refuse(self.name(key), "is not a field of a scenario")),
            None => Ok(()),
        }
    }
}

fn check_finite(field: &str, values: &[f32]) -> Result<(), ScenarioError> {
    if values.iter().all(|value| value.is_finite()) {
        return Ok(());
    }
    Err(refuse(field, "must be finite numbers"))
}

fn read_units(mut given: Fields) -> Result<(), ScenarioError> {
    for (name, unit) in units() {
        let stated: String = given.take(name)?;
        if stated != unit {
            return Err(refuse(
                given.name(name),
                format!("must be {unit:?}, not {stated:?}"),
            ));
        }
    }
    given.finish()
}

fn read_scenario(file: &mut Fields) -> Result<Scenario, ScenarioError> {
    let seed = file.take("seed")?;
    check_scenario_seed(seed).map_err(|problem| refuse("seed", problem))?;
    let obstacle = read_label(file, "obstacle")?;
    let variation = read_label(file, "variation")?;
    let conditions = file.take("conditions")?;
    let difficulty = file.number("difficulty", "from 0 to 1", |d| (0.0..=1.0).contains(&d))?;
    let settings_hash = file.take("settings_hash")?;
    let course = read_course(file.value("course")?)?;
    let start = read_start(file.object("start")?)?;
    check_start_on_course(start.position_m, &course)?;
    let driver = read_driver(file.object("driver")?)?;
    let time_limit_s = file.number("time_limit_s", "above 0 and at most 600", |limit| {
        limit > 0.0 && limit <= MAX_TIME_LIMIT_S
    })?;
    let car_values = read_car_values(file.object("car_values")?)?;
    check_air_fits(start.air_kg, car_values.tank_capacity_kg)?;
    let wind = read_wind(file.object("wind")?)?;
    let shoves = read_shoves(file.take("shoves")?)?;
    Ok(Scenario {
        seed,
        obstacle,
        variation,
        conditions,
        difficulty,
        settings_hash,
        course,
        start,
        driver,
        time_limit_s,
        car_values,
        wind,
        shoves,
    })
}

fn check_start_on_course(position_m: [f32; 3], course: &CourseSpec) -> Result<(), ScenarioError> {
    let bounds = course.bounds;
    let inside =
        (0..3).all(|axis| (bounds.min[axis]..=bounds.max[axis]).contains(&position_m[axis]));
    if !inside {
        return Err(refuse("start.position_m", "must be inside course.bounds"));
    }
    Ok(())
}

fn check_air_fits(air_kg: f32, tank_capacity_kg: f32) -> Result<(), ScenarioError> {
    if air_kg > tank_capacity_kg {
        return Err(refuse(
            "start.air_kg",
            format!("must be at most the tank's {tank_capacity_kg} kg, not {air_kg}"),
        ));
    }
    Ok(())
}

fn read_label(file: &mut Fields, key: &str) -> Result<String, ScenarioError> {
    let label: String = file.take(key)?;
    if label.trim().is_empty() {
        return Err(refuse(file.name(key), "must not be empty"));
    }
    Ok(label)
}

fn read_course(value: Value) -> Result<CourseSpec, ScenarioError> {
    let course = CourseSpec::from_json_str(&value.to_string()).map_err(|error| {
        let message = error.to_string();
        let problem = message.strip_prefix("course.json: ").unwrap_or(&message);
        refuse("course", problem)
    })?;
    let has_finish = course
        .pieces
        .iter()
        .any(|piece| matches!(piece, PieceSpec::Finish { .. }));
    if !has_finish {
        return Err(refuse(
            "course.pieces",
            "needs a finish, or no flight can succeed",
        ));
    }
    Ok(course)
}

fn read_start(mut start: Fields) -> Result<ScenarioStart, ScenarioError> {
    let position_m = start.numbers("position_m")?;
    let rotation_xyzw: [f32; 4] = start.numbers("rotation_xyzw")?;
    let length: f32 = rotation_xyzw.iter().map(|q| q * q).sum::<f32>().sqrt();
    if (length - 1.0).abs() > 1e-3 {
        return Err(refuse(
            start.name("rotation_xyzw"),
            "must be a unit quaternion",
        ));
    }
    let read = ScenarioStart {
        position_m,
        rotation_xyzw,
        velocity_m_s: start.numbers("velocity_m_s")?,
        spin_rad_s: start.numbers("spin_rad_s")?,
        air_kg: start.not_negative("air_kg")?,
    };
    start.finish()?;
    Ok(read)
}

fn read_driver(mut driver: Fields) -> Result<ScenarioDriver, ScenarioError> {
    let line_m: Vec<[f32; 2]> = driver.take("line_m")?;
    let field = driver.name("line_m");
    if !(2..=MAX_LINE_POINTS).contains(&line_m.len()) {
        return Err(refuse(
            field,
            format!("needs 2 to {MAX_LINE_POINTS} points"),
        ));
    }
    check_finite(&field, line_m.as_flattened())?;
    if line_m.windows(2).any(|pair| pair[0] == pair[1]) {
        return Err(refuse(field, "two points in a row are the same"));
    }
    let read = ScenarioDriver {
        line_m,
        speed_m_s: driver.positive("speed_m_s")?,
    };
    driver.finish()?;
    Ok(read)
}

fn read_car_values(mut car: Fields) -> Result<CarValues, ScenarioError> {
    let max_force_n: std::collections::BTreeMap<String, f32> = car.take("max_force_n")?;
    let field = car.name("max_force_n");
    let mut known = NOZZLE_NAMES.to_vec();
    known.sort_unstable();
    if !max_force_n.keys().eq(known.iter()) {
        return Err(refuse(
            field,
            format!("needs exactly the nozzles {}", NOZZLE_NAMES.join(", ")),
        ));
    }
    let forces: Vec<f32> = max_force_n.values().copied().collect();
    check_finite(&field, &forces)?;
    if forces.iter().any(|force| *force < 0.0) {
        return Err(refuse(field, "must be zero or more"));
    }
    let center_of_mass_m = car.numbers("center_of_mass_m")?;
    let inertia_kg_m2: [f32; 3] = car.numbers("inertia_kg_m2")?;
    if inertia_kg_m2.iter().any(|moment| *moment <= 0.0) {
        return Err(refuse(car.name("inertia_kg_m2"), "must be above zero"));
    }
    let latency_control_steps: usize = car.take("latency_control_steps")?;
    if latency_control_steps > MAX_DELAY_CONTROL_STEPS as usize {
        return Err(refuse(
            car.name("latency_control_steps"),
            format!("must be at most {MAX_DELAY_CONTROL_STEPS}"),
        ));
    }
    let stuck_nozzle: Option<(String, f32)> = car.take("stuck_nozzle")?;
    if let Some((name, healthy_n)) = &stuck_nozzle {
        let usable = healthy_n.is_finite() && *healthy_n >= 0.0;
        if !(NOZZLE_NAMES.contains(&name.as_str()) && usable) {
            return Err(refuse(
                car.name("stuck_nozzle"),
                "needs a nozzle's name and the force it had",
            ));
        }
        if max_force_n.get(name) != Some(&0.0) {
            return Err(refuse(
                car.name("max_force_n"),
                format!("the stuck nozzle {name} must push 0"),
            ));
        }
    }
    let read = CarValues {
        mass_kg: car.positive("mass_kg")?,
        center_of_mass_m,
        inertia_kg_m2,
        max_force_n,
        valve_time_constant_s: car.positive("valve_time_constant_s")?,
        tyre_friction_slip: car.not_negative("tyre_friction_slip")?,
        ground_friction: car.not_negative("ground_friction")?,
        thrust_scale: car.positive("thrust_scale")?,
        unlimited_air: car.take("unlimited_air")?,
        tank_capacity_kg: car.positive("tank_capacity_kg")?,
        latency_control_steps,
        noise_gravity_dir: car.not_negative("noise_gravity_dir")?,
        noise_spin_rad_s: car.not_negative("noise_spin_rad_s")?,
        noise_speed_m_s: car.not_negative("noise_speed_m_s")?,
        noise_height_m: car.not_negative("noise_height_m")?,
        stuck_nozzle,
    };
    car.finish()?;
    Ok(read)
}

fn read_wind(mut wind: Fields) -> Result<ScenarioWind, ScenarioError> {
    let read = ScenarioWind {
        mean_speed_m_s: wind.not_negative("mean_speed_m_s")?,
        gust_std_m_s: wind.not_negative("gust_std_m_s")?,
        gust_time_constant_s: wind.positive("gust_time_constant_s")?,
        direction_yaw_rad: wind.number("direction_yaw_rad", "a number", |_| true)?,
    };
    wind.finish()?;
    Ok(read)
}

fn read_shoves(values: Vec<Value>) -> Result<Vec<Shove>, ScenarioError> {
    if values.len() > MAX_SHOVES {
        return Err(refuse("shoves", format!("at most {MAX_SHOVES}")));
    }
    let mut shoves = Vec::new();
    for (index, value) in values.into_iter().enumerate() {
        let mut shove = Fields::open(value, &format!("shoves[{index}]"))?;
        let trigger: Trigger = shove.take("trigger")?;
        if let Trigger::InFlip(value) | Trigger::BeforeTouchdown(value) = trigger {
            check_finite(&shove.name("trigger"), &[value])?;
        }
        let read = Shove {
            trigger,
            point_m: Vector::from_array(shove.numbers("point_m")?),
            impulse_n_s: Vector::from_array(shove.numbers("impulse_n_s")?),
            angular_limit_n_m_s: shove.not_negative("angular_limit_n_m_s")?,
        };
        shove.finish()?;
        shoves.push(read);
    }
    Ok(shoves)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_training_seed_after_the_last_is_the_first() {
        assert_eq!(next_training_seed(TRAINING_SEEDS.start), 10_000_001);
        assert_eq!(next_training_seed(TRAINING_SEEDS.end - 1), 10_000_000);
    }
}

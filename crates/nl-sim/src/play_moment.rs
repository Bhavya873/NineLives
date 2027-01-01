//! A play moment (docs/contracts/play-moments.md): where the car was, and how it moved,
//! when a player's car was knocked off balance. This file owns the type, its checks and
//! its JSON; everything else carries the text or replays it
//! (`episode::Episode::start_from_moment`).

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::provenance::{default_physics_hash, text_hash, text_hash_value};
use crate::wind::WindLevel;
use crate::world::World;
use nl_rules::course::{BoundsSpec, CourseError, CourseSpec};
use nl_rules::modes::{DEFAULT_MODES_TOML, ModesConfig, ModesConfigError};

/// The moment format this build reads and writes.
pub const PLAY_MOMENT_VERSION: u32 = 1;

/// The repo's `configs/play.toml`, built into the library.
pub const DEFAULT_PLAY_TOML: &str = include_str!("../../../configs/play.toml");

/// The game world's course, the only course file a moment can name.
const PLAYGROUND_JSON: &str = include_str!("../../../courses/playground.json");

/// How far a rotation's length may be from 1 and still be accepted.
const ROTATION_LENGTH_SLACK: f32 = 1e-3;
/// A rotation this close to length 1 is left as it is, so reading a moment's own JSON
/// never changes it (and so never changes its id).
const ROTATION_UNIT_SLACK: f32 = 1e-6;

/// The limits of `configs/play.toml`.
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlayConfig {
    /// Largest moment text, in bytes.
    pub max_bytes: usize,
    /// Largest speed, in m/s.
    pub max_speed_m_s: f32,
    /// Largest spin size, in rad/s.
    pub max_spin_rad_s: f32,
    /// Largest air in the tank, in kg.
    pub max_air_kg: f32,
    /// The box a moment on flat ground must lie in, in m.
    pub flat_bounds: BoundsSpec,
}

impl PlayConfig {
    /// The repo's limits.
    pub fn built_in() -> Result<PlayConfig, PlayMomentError> {
        Ok(toml::from_str(DEFAULT_PLAY_TOML)?)
    }
}

/// The course a moment happened on: a name, never a course file.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum MomentCourse {
    /// `courses/playground.json`.
    Playground,
    /// The open flat ground.
    Flat,
}

impl MomentCourse {
    /// The course to build the world on; None for flat ground.
    pub fn course_spec(self) -> Result<Option<CourseSpec>, CourseError> {
        match self {
            MomentCourse::Playground => Ok(Some(CourseSpec::from_json_str(PLAYGROUND_JSON)?)),
            MomentCourse::Flat => Ok(None),
        }
    }
}

/// The physics preset the player was in.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum MomentMode {
    /// `[realistic]` in modes.toml.
    Realistic,
    /// `[arcade]` in modes.toml.
    Arcade,
}

/// The wind the player had set.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct MomentWind {
    /// Off, Breeze or Storm.
    pub level: WindLevel,
    /// Where it blew towards, as a heading about +Y, in rad (see `wind::Wind`).
    pub yaw_rad: f32,
}

/// One play moment, in world coordinates and SPEC §4 frames. `from_json` and `of_world`
/// only give moments that pass every check and are canonical: what a replay ignores has
/// one value, so moments that fly the same way share an id. The field order is the
/// canonical JSON's.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct PlayMoment {
    /// The format version, `PLAY_MOMENT_VERSION`.
    pub v: u32,
    /// `provenance::default_physics_hash` of the build that captured it.
    pub physics_hash: String,
    /// The course it happened on.
    pub course: MomentCourse,
    /// The physics preset.
    pub mode: MomentMode,
    /// The wind setting.
    pub wind: MomentWind,
    /// The car's position, in m.
    pub position_m: [f32; 3],
    /// The car's orientation, a unit quaternion (x, y, z, w).
    pub rotation_xyzw: [f32; 4],
    /// Velocity, in m/s.
    pub velocity_m_s: [f32; 3],
    /// Angular velocity, in rad/s.
    pub spin_rad_s: [f32; 3],
    /// Air in the tank, in kg; ignored with unlimited air.
    pub air_kg: f32,
}

/// Why a moment was refused. Every message about a moment names the field to fix.
#[derive(Debug, thiserror::Error)]
pub enum PlayMomentError {
    /// The text is longer than `max_bytes`.
    #[error("play moment: {bytes} bytes; at most {max}")]
    TooLarge { bytes: usize, max: usize },

    /// The text is not a JSON object, or has a missing, unknown or repeated field.
    #[error("play moment: {0}")]
    Json(#[from] serde_json::Error),

    /// One field holds something that is not allowed.
    #[error("play moment: `{field}` {problem}")]
    Field {
        field: &'static str,
        problem: String,
    },

    /// The built-in modes.toml is broken.
    #[error(transparent)]
    Modes(#[from] ModesConfigError),

    /// The built-in play.toml is broken.
    #[error("play.toml: {0}")]
    Config(#[from] toml::de::Error),

    /// The built-in playground course is broken.
    #[error(transparent)]
    Course(#[from] CourseError),
}

/// Why a JSON Lines list of moments was refused: the first bad line and its problem.
#[derive(Debug, thiserror::Error)]
#[error("line {line}: {problem}")]
pub struct PlayMomentLineError {
    /// The line number, from 1.
    pub line: usize,
    /// What is wrong with that line.
    pub problem: PlayMomentError,
}

/// The top level as raw values, so that each one is read, and refused, under its name.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RawMoment {
    v: Value,
    physics_hash: Value,
    course: Value,
    mode: Value,
    wind: Value,
    position_m: Value,
    rotation_xyzw: Value,
    velocity_m_s: Value,
    spin_rad_s: Value,
    air_kg: Value,
}

/// The `wind` object as raw values.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RawWind {
    level: Value,
    yaw_rad: Value,
}

impl PlayMoment {
    /// Reads and checks a moment's JSON: at most `max_bytes`, no unknown or missing
    /// fields, and every check of the contract. A rotation near length 1 is normalised.
    pub fn from_json(text: &str) -> Result<PlayMoment, PlayMomentError> {
        let config = PlayConfig::built_in()?;
        if text.len() > config.max_bytes {
            return Err(PlayMomentError::TooLarge {
                bytes: text.len(),
                max: config.max_bytes,
            });
        }
        PlayMoment::parse(text)?.checked(&config)
    }

    /// Reads a JSON Lines text, one moment per line (blank lines are skipped), each checked
    /// as `from_json` does. The error names the first bad line.
    pub fn from_json_lines(text: &str) -> Result<Vec<PlayMoment>, PlayMomentLineError> {
        let mut moments = Vec::new();
        for (index, line) in text.lines().enumerate() {
            if line.trim().is_empty() {
                continue;
            }
            let moment = PlayMoment::from_json(line).map_err(|problem| PlayMomentLineError {
                line: index + 1,
                problem,
            })?;
            moments.push(moment);
        }
        Ok(moments)
    }

    /// The moment of `world`'s car now. `course`, `mode` and `wind_level` say what the
    /// world was built and set with, which it cannot tell by name itself. Refused if the
    /// car is outside what a moment may hold (e.g. faster than `max_speed_m_s`).
    pub fn of_world(
        world: &World,
        course: MomentCourse,
        mode: MomentMode,
        wind_level: WindLevel,
    ) -> Result<PlayMoment, PlayMomentError> {
        let motion = world.chassis_motion();
        let moment = PlayMoment {
            v: PLAY_MOMENT_VERSION,
            physics_hash: default_physics_hash(),
            course,
            mode,
            wind: MomentWind {
                level: wind_level,
                yaw_rad: world.wind_direction_yaw_rad(),
            },
            position_m: motion.pose.position_m,
            rotation_xyzw: motion.pose.rotation_xyzw,
            velocity_m_s: motion.linear_velocity_m_s,
            spin_rad_s: motion.angular_velocity_rad_s,
            air_kg: world.air_kg(),
        };
        moment.checked(&PlayConfig::built_in()?)
    }

    /// The canonical JSON: one line, fields in a fixed order.
    pub fn to_json(&self) -> String {
        // Writing plain structs, strings and numbers cannot fail.
        serde_json::to_string(self).unwrap_or_default()
    }

    /// The id (16 hex digits): `text_hash` of the canonical JSON.
    pub fn id(&self) -> String {
        text_hash(&[&self.to_json()])
    }

    /// The id as a number: the seed a replay of this moment runs from.
    pub fn seed(&self) -> u64 {
        text_hash_value(&[&self.to_json()])
    }

    /// Reads each field's type, without the value checks.
    fn parse(text: &str) -> Result<PlayMoment, PlayMomentError> {
        // serde would also read a struct from an array of its values.
        let object: serde_json::Map<String, Value> = serde_json::from_str(text)?;
        let has_wind_object = object.get("wind").is_none_or(Value::is_object);
        if !has_wind_object {
            return Err(bad("wind", "must be an object with `level` and `yaw_rad`"));
        }
        // Parsed from the text again, so a repeated field is refused, not overwritten.
        let raw: RawMoment = serde_json::from_str(text)?;
        let wind: RawWind = read("wind", raw.wind)?;
        Ok(PlayMoment {
            v: read("v", raw.v)?,
            physics_hash: read("physics_hash", raw.physics_hash)?,
            course: read("course", raw.course)?,
            mode: read("mode", raw.mode)?,
            wind: MomentWind {
                level: read("wind.level", wind.level)?,
                yaw_rad: read("wind.yaw_rad", wind.yaw_rad)?,
            },
            position_m: read("position_m", raw.position_m)?,
            rotation_xyzw: read("rotation_xyzw", raw.rotation_xyzw)?,
            velocity_m_s: read("velocity_m_s", raw.velocity_m_s)?,
            spin_rad_s: read("spin_rad_s", raw.spin_rad_s)?,
            air_kg: read("air_kg", raw.air_kg)?,
        })
    }

    /// Every value check of the contract, then the canonical form.
    fn checked(mut self, config: &PlayConfig) -> Result<PlayMoment, PlayMomentError> {
        if self.v != PLAY_MOMENT_VERSION {
            let problem = format!("is {}; this build reads {PLAY_MOMENT_VERSION}", self.v);
            return Err(bad("v", problem));
        }
        if self.physics_hash != default_physics_hash() {
            return Err(bad(
                "physics_hash",
                "is from a build with different physics",
            ));
        }
        self.check_finite()?;
        self.check_limits(config)?;
        self.normalise_rotation()?;
        self.canonicalise()?;
        Ok(self)
    }

    /// Gives one value to whatever `Episode::start_from_moment` ignores, and to numbers
    /// that are written differently but mean the same motion.
    fn canonicalise(&mut self) -> Result<(), PlayMomentError> {
        // With unlimited air no thrust, Hop, controller or observation reads the tank.
        let modes = ModesConfig::from_toml_str(DEFAULT_MODES_TOML)?;
        let mode = match self.mode {
            MomentMode::Realistic => modes.realistic,
            MomentMode::Arcade => modes.arcade,
        };
        if mode.unlimited_air {
            self.air_kg = mode.tank_capacity_kg;
        }
        // With the wind off there is no speed and no gust, so no direction.
        if self.wind.level == WindLevel::Off {
            self.wind.yaw_rad = 0.0;
        }
        // q and -q are one rotation: keep the one whose first non-zero part, w first,
        // is positive.
        let [x, y, z, w] = self.rotation_xyzw;
        let lead = [w, x, y, z].into_iter().find(|&part| part != 0.0);
        if lead.is_some_and(|part| part < 0.0) {
            self.rotation_xyzw = self.rotation_xyzw.map(|part| -part);
        }
        self.forget_zero_signs();
        Ok(())
    }

    /// Turns every -0.0 into 0.0, which is written, and so named, differently.
    fn forget_zero_signs(&mut self) {
        let vectors = self
            .position_m
            .iter_mut()
            .chain(&mut self.velocity_m_s)
            .chain(&mut self.spin_rad_s)
            .chain(&mut self.rotation_xyzw);
        for value in vectors.chain([&mut self.wind.yaw_rad, &mut self.air_kg]) {
            // IEEE 754: -0.0 + 0.0 is 0.0, and every other number is unchanged.
            *value += 0.0;
        }
    }

    fn check_finite(&self) -> Result<(), PlayMomentError> {
        let fields: [(&'static str, &[f32]); 6] = [
            ("wind.yaw_rad", &[self.wind.yaw_rad]),
            ("position_m", &self.position_m),
            ("rotation_xyzw", &self.rotation_xyzw),
            ("velocity_m_s", &self.velocity_m_s),
            ("spin_rad_s", &self.spin_rad_s),
            ("air_kg", &[self.air_kg]),
        ];
        for (field, values) in fields {
            if !values.iter().all(|value| value.is_finite()) {
                return Err(bad(field, "must hold finite numbers"));
            }
        }
        Ok(())
    }

    /// Position inside the course's bounds; speed, spin and air inside play.toml.
    fn check_limits(&self, config: &PlayConfig) -> Result<(), PlayMomentError> {
        let course = self.course.course_spec()?;
        let bounds = course.map_or(config.flat_bounds, |course| course.bounds);
        if !bounds.contains(self.position_m) {
            return Err(bad("position_m", "is outside the course's bounds"));
        }
        if length(&self.velocity_m_s) > config.max_speed_m_s {
            let problem = format!("is faster than {} m/s", config.max_speed_m_s);
            return Err(bad("velocity_m_s", problem));
        }
        if length(&self.spin_rad_s) > config.max_spin_rad_s {
            let problem = format!("is faster than {} rad/s", config.max_spin_rad_s);
            return Err(bad("spin_rad_s", problem));
        }
        if !(0.0..=config.max_air_kg).contains(&self.air_kg) {
            let problem = format!("must be 0 to {} kg", config.max_air_kg);
            return Err(bad("air_kg", problem));
        }
        Ok(())
    }

    fn normalise_rotation(&mut self) -> Result<(), PlayMomentError> {
        let size = length(&self.rotation_xyzw);
        let error = (size - 1.0).abs();
        if error > ROTATION_LENGTH_SLACK {
            return Err(bad("rotation_xyzw", "must be a unit quaternion"));
        }
        if error > ROTATION_UNIT_SLACK {
            for part in &mut self.rotation_xyzw {
                *part /= size;
            }
        }
        Ok(())
    }
}

/// Reads one field's value, naming the field if it has the wrong type or name.
fn read<T: DeserializeOwned>(field: &'static str, value: Value) -> Result<T, PlayMomentError> {
    serde_json::from_value(value).map_err(|error| bad(field, format!("is not valid: {error}")))
}

fn bad(field: &'static str, problem: impl Into<String>) -> PlayMomentError {
    PlayMomentError::Field {
        field,
        problem: problem.into(),
    }
}

/// The length of a vector or quaternion (libm: the same on every platform).
fn length(values: &[f32]) -> f32 {
    libm::sqrtf(values.iter().map(|value| value * value).sum())
}

#[cfg(test)]
mod tests {
    // Test helpers may panic on bad setup; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]
    use serde_json::json;

    use super::*;

    /// A good moment as JSON.
    fn good() -> Value {
        json!({
            "v": 1,
            "physics_hash": default_physics_hash(),
            "course": "playground",
            "mode": "realistic",
            "wind": {"level": "off", "yaw_rad": 0.0},
            "position_m": [0, 1, 0],
            "rotation_xyzw": [0, 0, 0, 1],
            "velocity_m_s": [0, 0, 0],
            "spin_rad_s": [0, 0, 0],
            "air_kg": 260.0
        })
    }

    /// The error for the good moment with `field` (a JSON pointer) set to `value`.
    fn refusal(field: &str, value: Value) -> String {
        let mut moment = good();
        *moment.pointer_mut(field).unwrap() = value;
        PlayMoment::from_json(&moment.to_string())
            .unwrap_err()
            .to_string()
    }

    #[test]
    fn a_bad_line_in_a_list_is_named_and_blank_lines_are_skipped() {
        let good = good().to_string();

        let moments = PlayMoment::from_json_lines(&format!("{good}\n\n{good}\n")).unwrap();
        let error = PlayMoment::from_json_lines(&format!("{good}\n\n{{}}\n")).unwrap_err();

        assert_eq!(moments.len(), 2);
        assert!(
            error.to_string().starts_with("line 3: play moment:"),
            "{error}"
        );
    }

    #[test]
    fn a_moment_survives_a_round_trip_and_keeps_its_id() {
        let first = PlayMoment::from_json(&good().to_string()).unwrap();

        let second = PlayMoment::from_json(&first.to_json()).unwrap();

        assert_eq!(second, first);
        assert_eq!(second.to_json(), first.to_json());
        assert_eq!(second.id(), first.id());
        assert_eq!(first.id(), format!("{:016x}", first.seed()));
    }

    #[test]
    fn the_id_is_of_the_canonical_text_not_the_text_given() {
        let spaced = serde_json::to_string_pretty(&good()).unwrap();

        let from_spaced = PlayMoment::from_json(&spaced).unwrap();
        let from_compact = PlayMoment::from_json(&good().to_string()).unwrap();

        assert_eq!(from_spaced.id(), from_compact.id());
    }

    #[test]
    fn a_rotation_close_to_unit_length_is_normalised_once() {
        let mut moment = good();
        moment["rotation_xyzw"] = json!([0.0, 0.0, 0.6003, 0.8004]);

        let first = PlayMoment::from_json(&moment.to_string()).unwrap();
        let second = PlayMoment::from_json(&first.to_json()).unwrap();

        assert!((length(&first.rotation_xyzw) - 1.0).abs() <= ROTATION_UNIT_SLACK);
        assert_eq!(second.id(), first.id());
    }

    #[test]
    fn each_bad_field_is_refused_by_name() {
        let cases = [
            ("/v", json!(2), "`v`"),
            ("/physics_hash", json!("0000000000000000"), "`physics_hash`"),
            ("/course", json!("gauntlet"), "`course`"),
            ("/mode", json!("Realistic"), "`mode`"),
            ("/wind", json!(["off", 0.0]), "`wind`"),
            ("/wind/level", json!("gale"), "`wind.level`"),
            ("/wind/yaw_rad", json!(1e39), "`wind.yaw_rad`"),
            ("/position_m", json!([0, 1]), "`position_m`"),
            ("/position_m", json!([1600, 1, 0]), "`position_m`"),
            ("/position_m", json!([0, null, 0]), "`position_m`"),
            ("/rotation_xyzw", json!([0, 0, 0, 1.01]), "`rotation_xyzw`"),
            ("/velocity_m_s", json!([121, 0, 0]), "`velocity_m_s`"),
            ("/velocity_m_s", json!([1e39, 0, 0]), "`velocity_m_s`"),
            ("/spin_rad_s", json!([0, 41, 0]), "`spin_rad_s`"),
            ("/air_kg", json!(261), "`air_kg`"),
            ("/air_kg", json!(-1), "`air_kg`"),
            ("/air_kg", json!("full"), "`air_kg`"),
        ];
        for (field, value, name) in cases {
            let message = refusal(field, value.clone());

            assert!(message.contains(name), "{field} = {value}: {message}");
        }
    }

    #[test]
    fn unknown_missing_and_repeated_fields_are_refused_by_name() {
        let mut extra = good();
        extra["player"] = json!("someone");
        let mut extra_wind = good();
        extra_wind["wind"]["gust"] = json!(1);
        let mut missing = good();
        missing.as_object_mut().unwrap().remove("air_kg");
        let repeated = good().to_string().replacen('{', "{\"v\":1,", 1);

        for (text, name) in [
            (extra.to_string(), "player"),
            (extra_wind.to_string(), "gust"),
            (missing.to_string(), "air_kg"),
            (repeated, "`v`"),
        ] {
            let message = PlayMoment::from_json(&text).unwrap_err().to_string();

            assert!(message.contains(name), "{text}: {message}");
        }
    }

    #[test]
    fn text_over_the_size_limit_or_not_an_object_is_refused() {
        let long = format!("{}{}", good(), " ".repeat(1024));
        let values: Vec<Value> = good().as_object().unwrap().values().cloned().collect();

        assert!(matches!(
            PlayMoment::from_json(&long),
            Err(PlayMomentError::TooLarge { .. })
        ));
        assert!(PlayMoment::from_json(&json!(values).to_string()).is_err());
        assert!(PlayMoment::from_json("not json").is_err());
    }

    #[test]
    fn flat_ground_has_its_own_bounds() {
        let mut moment = good();
        moment["course"] = json!("flat");
        moment["position_m"] = json!([1600, 1, 0]);

        assert!(PlayMoment::from_json(&moment.to_string()).is_ok());
    }
}

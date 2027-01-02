//! The obstacle catalogue (configs/obstacles.toml): the one list of stage G obstacles, their
//! variations and the conditions mixed into them. This module reads and checks it;
//! `scenario_gen` builds a seed's scenario from it.
//!
//! A new variation or obstacle is a TOML table made of the piece kinds here, so adding one
//! needs no code. Every error names the table and the value to fix.

use std::collections::BTreeMap;
use std::sync::OnceLock;

use serde::Deserialize;
use serde::de::DeserializeOwned;

use crate::course_gen::FlipPlates;
use crate::provenance::text_hash;

/// The repo's `configs/obstacles.toml`, built in so tests and runners share it.
pub const DEFAULT_OBSTACLES_TOML: &str = include_str!("../../../configs/obstacles.toml");
/// The only catalogue version this build reads.
const OBSTACLES_VERSION: i64 = 1;

/// Why obstacles.toml could not be used.
#[derive(Debug, thiserror::Error)]
pub enum ObstaclesError {
    #[error("obstacles.toml: {0}")]
    Toml(#[from] toml::de::Error),

    #[error("obstacles.toml: {place}: {problem}")]
    Bad { place: String, problem: String },
}

fn bad(place: impl Into<String>, problem: impl Into<String>) -> ObstaclesError {
    ObstaclesError::Bad {
        place: place.into(),
        problem: problem.into(),
    }
}

/// Sizes by name, each [easy, hard].
pub type Sizes = BTreeMap<String, [f32; 2]>;

/// `[generator]`: what every scenario shares.
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GeneratorConfig {
    /// 0 to 1: how far from easy towards hard sizes, speeds and spins are drawn.
    pub difficulty: f32,
    /// Height of the car's centre at the start, in m.
    pub start_height_m: f32,
    /// Flat floor before the first piece, in m.
    pub run_up_m: f32,
    /// Floor either side of the pieces, in m.
    pub half_width_m: f32,
    /// The start and driver speed, [easy, hard], in m/s.
    pub speed_m_s: [f32; 2],
    /// The shortest time limit a scenario gets, in s.
    pub min_time_limit_s: f32,
}

/// A condition mixed into scenarios.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum ConditionKind {
    OffCentre,
    Spinning,
    LowAir,
    Wind,
    Shoves,
    StuckNozzle,
}

impl ConditionKind {
    /// Every condition.
    pub const ALL: [ConditionKind; 6] = [
        ConditionKind::OffCentre,
        ConditionKind::Spinning,
        ConditionKind::LowAir,
        ConditionKind::Wind,
        ConditionKind::Shoves,
        ConditionKind::StuckNozzle,
    ];

    /// The condition's table name.
    pub fn name(self) -> &'static str {
        match self {
            ConditionKind::OffCentre => "off_centre",
            ConditionKind::Spinning => "spinning",
            ConditionKind::LowAir => "low_air",
            ConditionKind::Wind => "wind",
            ConditionKind::Shoves => "shoves",
            ConditionKind::StuckNozzle => "stuck_nozzle",
        }
    }

    /// The sizes the condition needs, each with the largest value it may take.
    fn sizes(self) -> &'static [(&'static str, f32)] {
        match self {
            ConditionKind::OffCentre => &[
                ("offset_m", f32::MAX),
                ("run_up_m", f32::MAX),
                ("yaw_deg", 45.0),
            ],
            ConditionKind::Spinning => &[
                ("run_up_m", f32::MAX),
                ("spin_rad_s", f32::MAX),
                ("tilt_deg", 45.0),
            ],
            ConditionKind::LowAir => &[("air_share", 1.0)],
            ConditionKind::Wind | ConditionKind::Shoves => &[("strength", 1.0)],
            ConditionKind::StuckNozzle => &[],
        }
    }
}

/// `[conditions.<name>]`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Condition {
    pub name: String,
    pub text: String,
    pub enabled: bool,
    /// The share of scenarios it joins, 0 to 1.
    pub chance: f32,
    #[serde(default)]
    pub sizes: Sizes,
}

/// A kind of course piece an obstacle is made of.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PieceKind {
    Ramp,
    Kicker,
    FlipPlate,
    KickPlate,
    Halfpipe,
    TableTop,
    SlipperyPatch,
}

impl PieceKind {
    /// The sizes a piece of this kind must have.
    fn required_sizes(self) -> &'static [&'static str] {
        match self {
            PieceKind::Ramp | PieceKind::Kicker => &["angle_deg", "radius_m", "width_m"],
            PieceKind::FlipPlate => &["strength"],
            PieceKind::KickPlate => &[],
            PieceKind::Halfpipe => &["length_m", "radius_m"],
            PieceKind::TableTop => &["height_m"],
            PieceKind::SlipperyPatch => &["grip", "length_m", "width_m"],
        }
    }

    /// The sizes it may also have.
    fn optional_sizes(self) -> &'static [&'static str] {
        match self {
            PieceKind::KickPlate => &["angular_roll_n_m_s", "impulse_side_n_s", "impulse_up_n_s"],
            PieceKind::TableTop => &["deck_m", "end_height_m", "upper_height_m"],
            _ => &[],
        }
    }

    fn takes(self, size: &str) -> bool {
        self.required_sizes().contains(&size) || self.optional_sizes().contains(&size)
    }
}

/// Which side of the lane a piece sits on or pushes towards.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SideRule {
    Left,
    Right,
    /// Drawn evenly.
    Either,
    /// The other side from the piece before.
    Opposite,
}

/// One piece of a variation, laid along the driver's line.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PieceEntry {
    pub kind: PieceKind,
    /// Flat floor between the piece before and this one, [easy, hard], in m.
    #[serde(default)]
    pub gap_m: Option<[f32; 2]>,
    /// Starts level with the piece before instead of after it.
    #[serde(default)]
    pub beside: bool,
    /// The piece and the line after it turn by this much, to a drawn side.
    #[serde(default)]
    pub turn_deg: Option<[f32; 2]>,
    /// The piece sits this far off the line, towards its side if it has one.
    #[serde(default)]
    pub offset_m: Option<[f32; 2]>,
    /// The driver's line moves with the piece's offset.
    #[serde(default)]
    pub follow: bool,
    #[serde(default)]
    pub side: Option<SideRule>,
    /// A flip plate's preset in pieces.json.
    #[serde(default)]
    pub preset: Option<String>,
    /// This piece's sizes, over the obstacle's.
    #[serde(default)]
    pub sizes: Sizes,
}

impl PieceEntry {
    /// The sizes of this piece: the obstacle's that its kind takes, then its own.
    pub fn merged_sizes(&self, obstacle: &Sizes) -> Sizes {
        obstacle
            .iter()
            .filter(|(name, _)| self.kind.takes(name))
            .chain(&self.sizes)
            .map(|(name, range)| (name.clone(), *range))
            .collect()
    }
}

/// `[<obstacle>.variations.<name>]`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Variation {
    pub name: String,
    pub enabled: bool,
    /// Its weight against the obstacle's other variations.
    pub chance: f32,
    pub pieces: Vec<PieceEntry>,
}

/// `[<obstacle>]`.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Obstacle {
    pub name: String,
    pub text: String,
    pub enabled: bool,
    /// Its weight against the other obstacles.
    pub chance: f32,
    /// No scenario of this obstacle starts or drives faster than this, in m/s.
    pub top_speed_m_s: f32,
    /// True while the top speed rests on a similar shape rather than a measurement.
    pub top_speed_provisional: bool,
    pub top_speed_source: String,
    /// The task card that added it.
    pub card: String,
    /// Flat floor kept after its last piece at least, in m.
    pub run_out_m: f32,
    #[serde(default)]
    pub sizes: Sizes,
    pub variations: BTreeMap<String, Variation>,
}

/// A checked catalogue.
#[derive(Debug, Clone, PartialEq)]
pub struct Obstacles {
    pub generator: GeneratorConfig,
    pub conditions: BTreeMap<ConditionKind, Condition>,
    pub obstacles: BTreeMap<String, Obstacle>,
    /// The fingerprint of the text it was read from.
    pub hash: String,
}

impl Obstacles {
    /// The built-in obstacles.toml, read once.
    pub fn built_in() -> Result<&'static Obstacles, String> {
        static CATALOGUE: OnceLock<Result<Obstacles, String>> = OnceLock::new();
        CATALOGUE
            .get_or_init(|| {
                Obstacles::from_toml_str(DEFAULT_OBSTACLES_TOML).map_err(|e| e.to_string())
            })
            .as_ref()
            .map_err(Clone::clone)
    }

    /// Parses and checks the text of an obstacles.toml.
    pub fn from_toml_str(text: &str) -> Result<Obstacles, ObstaclesError> {
        let mut table: toml::Table = text.parse()?;
        match table.remove("version").and_then(|value| value.as_integer()) {
            Some(OBSTACLES_VERSION) => {}
            _ => return Err(bad("version", format!("must be {OBSTACLES_VERSION}"))),
        }
        let generator: GeneratorConfig = take_table(&mut table, "generator")?;
        check_generator(&generator)?;
        let conditions = read_conditions(take_table(&mut table, "conditions")?)?;
        let mut obstacles = BTreeMap::new();
        for (id, value) in table {
            let obstacle: Obstacle = read(value, &id)?;
            check_obstacle(&id, &obstacle)?;
            obstacles.insert(id, obstacle);
        }
        Ok(Obstacles {
            generator,
            conditions,
            obstacles,
            hash: text_hash(&[text]),
        })
    }

    /// Refuses a flip plate whose preset pieces.json does not have.
    pub fn check_presets(&self, plates: Option<&FlipPlates>) -> Result<(), ObstaclesError> {
        let presets: Vec<&str> = plates
            .iter()
            .flat_map(|plates| &plates.presets)
            .map(|preset| preset.name.as_str())
            .collect();
        for (id, obstacle) in &self.obstacles {
            for (name, variation) in &obstacle.variations {
                for preset in variation.pieces.iter().filter_map(|p| p.preset.as_deref()) {
                    if !presets.contains(&preset) {
                        return Err(bad(
                            format!("{id}.variations.{name}"),
                            format!(
                                "pieces.json has no flip plate preset {preset:?}; it has {}",
                                presets.join(", ")
                            ),
                        ));
                    }
                }
            }
        }
        Ok(())
    }
}

fn read<T: DeserializeOwned>(value: toml::Value, place: &str) -> Result<T, ObstaclesError> {
    value
        .try_into()
        .map_err(|error: toml::de::Error| bad(place, error.message()))
}

fn take_table<T: DeserializeOwned>(
    table: &mut toml::Table,
    name: &str,
) -> Result<T, ObstaclesError> {
    let value = table.remove(name).ok_or_else(|| bad(name, "is missing"))?;
    read(value, name)
}

fn check_generator(config: &GeneratorConfig) -> Result<(), ObstaclesError> {
    if !(0.0..=1.0).contains(&config.difficulty) {
        return Err(bad("generator.difficulty", "must be from 0 to 1"));
    }
    let [easy, hard] = config.speed_m_s;
    let positive = [
        ("generator.start_height_m", config.start_height_m),
        ("generator.run_up_m", config.run_up_m),
        ("generator.half_width_m", config.half_width_m),
        ("generator.speed_m_s", easy),
        ("generator.speed_m_s", hard),
        ("generator.min_time_limit_s", config.min_time_limit_s),
    ];
    for (place, value) in positive {
        check_positive(place, value)?;
    }
    Ok(())
}

fn check_positive(place: &str, value: f32) -> Result<(), ObstaclesError> {
    if !(value.is_finite() && value > 0.0) {
        return Err(bad(place, format!("must be above zero, not {value}")));
    }
    Ok(())
}

fn check_chance(place: &str, chance: f32) -> Result<(), ObstaclesError> {
    if !(chance.is_finite() && chance >= 0.0) {
        return Err(bad(
            format!("{place}.chance"),
            format!("must be zero or more, not {chance}"),
        ));
    }
    Ok(())
}

fn read_conditions(
    mut table: toml::Table,
) -> Result<BTreeMap<ConditionKind, Condition>, ObstaclesError> {
    let mut conditions = BTreeMap::new();
    for kind in ConditionKind::ALL {
        let Some(value) = table.remove(kind.name()) else {
            continue;
        };
        let place = format!("conditions.{}", kind.name());
        let condition: Condition = read(value, &place)?;
        check_condition(&place, kind, &condition)?;
        conditions.insert(kind, condition);
    }
    if let Some(name) = table.keys().next() {
        let known: Vec<&str> = ConditionKind::ALL.iter().map(|kind| kind.name()).collect();
        return Err(bad(
            format!("conditions.{name}"),
            format!(
                "is not a condition; the conditions are {}",
                known.join(", ")
            ),
        ));
    }
    Ok(conditions)
}

fn check_condition(
    place: &str,
    kind: ConditionKind,
    condition: &Condition,
) -> Result<(), ObstaclesError> {
    check_chance(place, condition.chance)?;
    if condition.chance > 1.0 {
        return Err(bad(format!("{place}.chance"), "must be at most 1"));
    }
    let wanted: Vec<&str> = kind.sizes().iter().map(|(name, _)| *name).collect();
    let given: Vec<&str> = condition.sizes.keys().map(String::as_str).collect();
    if given != wanted {
        return Err(bad(
            format!("{place}.sizes"),
            format!("must be exactly [{}]", wanted.join(", ")),
        ));
    }
    for (name, most) in kind.sizes() {
        for value in condition.sizes[*name] {
            let place = format!("{place}.sizes.{name}");
            check_positive(&place, value)?;
            if value > *most {
                return Err(bad(place, format!("must be at most {most}, not {value}")));
            }
        }
    }
    Ok(())
}

fn check_obstacle(id: &str, obstacle: &Obstacle) -> Result<(), ObstaclesError> {
    check_chance(id, obstacle.chance)?;
    check_positive(&format!("{id}.top_speed_m_s"), obstacle.top_speed_m_s)?;
    check_positive(&format!("{id}.run_out_m"), obstacle.run_out_m)?;
    let labels = [
        ("name", &obstacle.name),
        ("text", &obstacle.text),
        ("top_speed_source", &obstacle.top_speed_source),
        ("card", &obstacle.card),
    ];
    if let Some((field, _)) = labels.iter().find(|(_, value)| value.trim().is_empty()) {
        return Err(bad(format!("{id}.{field}"), "must not be empty"));
    }
    if obstacle.variations.is_empty() {
        return Err(bad(id, "needs at least one variation"));
    }
    for (name, variation) in &obstacle.variations {
        check_variation(&format!("{id}.variations.{name}"), obstacle, variation)?;
    }
    for size in obstacle.sizes.keys() {
        let used = obstacle
            .variations
            .values()
            .flat_map(|variation| &variation.pieces)
            .any(|piece| piece.kind.takes(size));
        if !used {
            return Err(bad(
                format!("{id}.sizes.{size}"),
                "no piece takes this size",
            ));
        }
    }
    Ok(())
}

fn check_variation(
    place: &str,
    obstacle: &Obstacle,
    variation: &Variation,
) -> Result<(), ObstaclesError> {
    check_chance(place, variation.chance)?;
    if variation.pieces.is_empty() {
        return Err(bad(format!("{place}.pieces"), "needs at least one piece"));
    }
    for (index, piece) in variation.pieces.iter().enumerate() {
        let place = format!("{place}.pieces[{index}]");
        check_placement(&place, index, piece)?;
        check_sizes(&place, piece, &obstacle.sizes)?;
    }
    Ok(())
}

/// Checks where a piece goes: the fields that depend on its place and kind.
fn check_placement(place: &str, index: usize, piece: &PieceEntry) -> Result<(), ObstaclesError> {
    let first = index == 0;
    let rules = [
        (
            first && (piece.beside || piece.gap_m.is_some()),
            "the first piece starts after generator.run_up_m, so it takes no gap_m or beside",
        ),
        (
            first && piece.side == Some(SideRule::Opposite),
            "the first piece has none before it to be opposite to",
        ),
        (
            !first && piece.beside == piece.gap_m.is_some(),
            "needs either gap_m or beside = true",
        ),
        (
            piece.follow && piece.offset_m.is_none(),
            "follow needs offset_m",
        ),
        (
            piece.kind == PieceKind::Kicker && piece.side.is_none(),
            "a kicker needs a side",
        ),
        (
            (piece.kind == PieceKind::FlipPlate) != piece.preset.is_some(),
            "a flip_plate, and only a flip_plate, needs a preset",
        ),
    ];
    if let Some((_, problem)) = rules.iter().find(|(broken, _)| *broken) {
        return Err(bad(place, *problem));
    }
    for (name, range) in [
        ("gap_m", piece.gap_m),
        ("turn_deg", piece.turn_deg),
        ("offset_m", piece.offset_m),
    ] {
        for value in range.into_iter().flatten() {
            check_positive(&format!("{place}.{name}"), value)?;
        }
    }
    if piece.turn_deg.into_iter().flatten().any(|deg| deg > 45.0) {
        return Err(bad(format!("{place}.turn_deg"), "must be at most 45"));
    }
    Ok(())
}

fn check_sizes(place: &str, piece: &PieceEntry, obstacle: &Sizes) -> Result<(), ObstaclesError> {
    if let Some(name) = piece.sizes.keys().find(|name| !piece.kind.takes(name)) {
        let known = [piece.kind.required_sizes(), piece.kind.optional_sizes()].concat();
        return Err(bad(
            format!("{place}.sizes.{name}"),
            format!(
                "is not a size of this kind; its sizes are {}",
                known.join(", ")
            ),
        ));
    }
    let sizes = piece.merged_sizes(obstacle);
    if let Some(name) = piece
        .kind
        .required_sizes()
        .iter()
        .find(|name| !sizes.contains_key(**name))
    {
        return Err(bad(place, format!("needs the size {name}")));
    }
    for (name, range) in &sizes {
        for value in range {
            check_positive(&format!("{place}.sizes.{name}"), *value)?;
        }
    }
    let kicks = ["impulse_side_n_s", "impulse_up_n_s"];
    if piece.kind == PieceKind::KickPlate {
        if !kicks.iter().any(|name| sizes.contains_key(*name)) {
            return Err(bad(place, "a kick_plate needs an impulse"));
        }
        let sideways = ["angular_roll_n_m_s", "impulse_side_n_s"];
        if piece.side.is_none() && sideways.iter().any(|name| sizes.contains_key(*name)) {
            return Err(bad(place, "a sideways or rolling kick needs a side"));
        }
    }
    if sizes.contains_key("end_height_m") && sizes.contains_key("upper_height_m") {
        return Err(bad(place, "takes end_height_m or upper_height_m, not both"));
    }
    if let (Some(upper), Some(height)) = (sizes.get("upper_height_m"), sizes.get("height_m"))
        && upper[0].min(upper[1]) <= height[0].max(height[1])
    {
        return Err(bad(place, "upper_height_m must stay above every height_m"));
    }
    Ok(())
}

//! Draws a seed's stage G scenario from the obstacle catalogue (`obstacles`).
//!
//! Every obstacle, variation and condition draws from a ChaCha8 stream of its own, named
//! after it. The obstacle (and its variation) is the one whose `−ln(u) / chance` is lowest,
//! so switching one off or changing its chance only moves the seeds it wins or stops
//! winning, and never changes what another one draws.
//!
//! The pieces are laid along the driver's line, which turns and shifts with them. As in
//! Stage D, the flat after a piece is at least as long as the car can fly past it, so it
//! lands before the next piece and the finish.

use std::collections::BTreeMap;

use rand::RngExt;
use rand_chacha::ChaCha8Rng;

use crate::checkpoint::PlaceCarError;
use crate::conventions::{GRAVITY_M_S2, NOZZLE_COUNT};
use crate::course::{BoundsSpec, CourseError, CourseSpec, PieceSpec, Side, StartSpec, check_piece};
use crate::course_build::{KICK_PLATE_LENGTH_M, TableTop, ramp_lip_height_m, wall_ramp_dims};
use crate::course_gen::{FlipPlates, FlipPreset, flight_distance_m};
use crate::driving_stages::{BOUNDS_HIGH_M, BOUNDS_LOW_M, stream_rng};
use crate::hash::{FNV_OFFSET_BASIS, fnv1a_add_bytes};
use crate::math::{Rotation, Vector};
use crate::obstacles::{
    Condition, ConditionKind, Obstacle, Obstacles, PieceEntry, PieceKind, SideRule, Sizes,
    Variation,
};
use crate::outside_forces::{OutsideForcesConfig, Shove, Shoves};
use crate::randomization::{CarValues, EpisodeVariation};
use crate::scenario::{Scenario, ScenarioDriver, ScenarioStart, ScenarioWind, check_scenario_seed};
use crate::scenarios::ScenariosConfig;
use crate::wind::WindLevelConfig;

/// Named streams have this bit set, clear of the numbered streams the other draws use.
const NAMED_STREAM_BIT: u64 = 1 << 63;

/// One named stream of a seed's draws.
struct Draws {
    rng: ChaCha8Rng,
    difficulty: f32,
}

impl Draws {
    fn new(seed: u64, name: &str, difficulty: f32) -> Draws {
        let stream = fnv1a_add_bytes(FNV_OFFSET_BASIS, name.as_bytes()) | NAMED_STREAM_BIT;
        Draws {
            rng: stream_rng(seed, stream),
            difficulty,
        }
    }

    /// From 0 up to, not including, 1.
    fn unit(&mut self) -> f32 {
        self.rng.random_range(0.0..1.0)
    }

    /// From `easy` towards `hard`, as far as the difficulty says.
    fn size(&mut self, [easy, hard]: [f32; 2]) -> f32 {
        easy + self.unit() * self.difficulty * (hard - easy)
    }

    /// −1 or 1, evenly.
    fn sign(&mut self) -> f32 {
        if self.unit() < 0.5 { -1.0 } else { 1.0 }
    }

    fn direction_rad(&mut self) -> f32 {
        self.unit() * std::f32::consts::TAU
    }
}

/// The entry that comes first, each drawing `−ln(u) / chance` from its own stream; its
/// stream goes on to draw what it is made of. None if no chance is above 0.
fn race<'a, T>(
    seed: u64,
    difficulty: f32,
    entries: impl Iterator<Item = (String, f32, &'a T)>,
) -> Option<(String, &'a T, Draws)> {
    let mut first: Option<(f64, String, &'a T, Draws)> = None;
    for (name, chance, entry) in entries.filter(|(_, chance, _)| *chance > 0.0) {
        let mut draws = Draws::new(seed, &name, difficulty);
        let score = -libm::log(1.0 - f64::from(draws.unit())) / f64::from(chance);
        if first.as_ref().is_none_or(|(best, ..)| score < *best) {
            first = Some((score, name, entry, draws));
        }
    }
    first.map(|(_, name, entry, draws)| (name, entry, draws))
}

fn switched_on(variation: &Variation) -> bool {
    variation.enabled && variation.chance > 0.0
}

/// The obstacle and variation of `seed`, with the variation's stream.
fn pick(catalogue: &Obstacles, seed: u64) -> Option<(&str, &Obstacle, &str, &Variation, Draws)> {
    let difficulty = catalogue.generator.difficulty;
    let obstacles = catalogue
        .obstacles
        .iter()
        .filter(|(_, obstacle)| obstacle.enabled && obstacle.variations.values().any(switched_on))
        .map(|(id, obstacle)| (id.clone(), obstacle.chance, obstacle));
    let (id, obstacle, _) = race(seed, difficulty, obstacles)?;
    let variations = obstacle
        .variations
        .iter()
        .filter(|(_, variation)| variation.enabled)
        .map(|(name, variation)| (format!("{id}/{name}"), variation.chance, variation));
    let (full_name, variation, draws) = race(seed, difficulty, variations)?;
    let (id, _) = catalogue.obstacles.get_key_value(&id)?;
    let name = &full_name[id.len() + 1..];
    let (name, _) = obstacle.variations.get_key_value(name)?;
    Some((id, obstacle, name, variation, draws))
}

/// How a spinning take-off starts.
#[derive(Clone, Copy)]
struct Spin {
    tilt_rad: f32,
    tilt_axis_rad: f32,
    spin_rad_s: [f32; 3],
}

/// The conditions this seed drew.
#[derive(Default)]
struct Mixed {
    names: Vec<String>,
    /// How far right of the line the car starts, in m, and its turn off it, in rad.
    off_centre: Option<(f32, f32)>,
    spin: Option<Spin>,
    /// The flat before the first piece, in m, if a take-off condition shortens it.
    run_up_m: Option<f32>,
    air_share: Option<f32>,
    /// Share of the storm wind, and where it blows towards in rad.
    wind: Option<(f32, f32)>,
    shove_strength: Option<f32>,
    stuck_nozzle: Option<usize>,
}

fn mix(catalogue: &Obstacles, seed: u64) -> Mixed {
    let mut mixed = Mixed::default();
    for (&kind, condition) in &catalogue.conditions {
        let name = format!("conditions/{}", kind.name());
        let mut draws = Draws::new(seed, &name, catalogue.generator.difficulty);
        if !(condition.enabled && draws.unit() < condition.chance) {
            continue;
        }
        mixed.names.push(kind.name().to_string());
        add_condition(&mut mixed, kind, condition, &mut draws);
    }
    mixed
}

impl Mixed {
    /// A take-off condition starts close to the first piece, so the car reaches it as it
    /// started.
    fn shorten_run_up(&mut self, run_up_m: f32) {
        self.run_up_m = Some(self.run_up_m.map_or(run_up_m, |other| other.min(run_up_m)));
    }
}

/// Draws `kind`'s sizes into `mixed`. The catalogue check guarantees they are there.
fn add_condition(mixed: &mut Mixed, kind: ConditionKind, condition: &Condition, draws: &mut Draws) {
    let sizes = &condition.sizes;
    let size = |draws: &mut Draws, name: &str| draws.size(sizes[name]);
    match kind {
        ConditionKind::OffCentre => {
            let offset_m = size(draws, "offset_m") * draws.sign();
            let yaw_rad = size(draws, "yaw_deg").to_radians() * draws.sign();
            mixed.off_centre = Some((offset_m, yaw_rad));
            mixed.shorten_run_up(size(draws, "run_up_m"));
        }
        ConditionKind::Spinning => {
            mixed.shorten_run_up(size(draws, "run_up_m"));
            let tilt_rad = size(draws, "tilt_deg").to_radians();
            let tilt_axis_rad = draws.direction_rad();
            let spin = crate::chaos::random_direction(&mut draws.rng) * size(draws, "spin_rad_s");
            mixed.spin = Some(Spin {
                tilt_rad,
                tilt_axis_rad,
                spin_rad_s: spin.to_array(),
            });
        }
        ConditionKind::LowAir => mixed.air_share = Some(size(draws, "air_share")),
        ConditionKind::Wind => {
            let strength = size(draws, "strength");
            mixed.wind = Some((strength, draws.direction_rad()));
        }
        ConditionKind::Shoves => mixed.shove_strength = Some(size(draws, "strength")),
        ConditionKind::StuckNozzle => {
            mixed.stuck_nozzle = Some(draws.rng.random_range(0..NOZZLE_COUNT));
        }
    }
}

/// The yaw's forward and right directions on the ground (x, z). Yaw turns about +Y, so a
/// positive yaw swings +X towards −Z (SPEC §4).
fn directions(yaw_rad: f32) -> ([f32; 2], [f32; 2]) {
    let (sin, cos) = (libm::sinf(yaw_rad), libm::cosf(yaw_rad));
    ([cos, -sin], [sin, cos])
}

fn moved(from: [f32; 2], direction: [f32; 2], distance_m: f32) -> [f32; 2] {
    [
        from[0] + direction[0] * distance_m,
        from[1] + direction[1] * distance_m,
    ]
}

/// A world-frame vector given for a course along +X, turned to `yaw_rad`.
fn turned([x, y, z]: [f32; 3], yaw_rad: f32) -> [f32; 3] {
    let (forward, right) = directions(yaw_rad);
    [
        x * forward[0] + z * right[0],
        y,
        x * forward[1] + z * right[1],
    ]
}

/// One piece as drawn: everything but where it goes.
struct Shape<'a> {
    kind: PieceKind,
    sizes: BTreeMap<String, f32>,
    /// −1 left, 1 right, for a piece with a side.
    side: Option<f32>,
    preset: Option<&'a FlipPreset>,
}

impl Shape<'_> {
    fn size(&self, name: &str) -> f32 {
        self.sizes.get(name).copied().unwrap_or_default()
    }

    fn ramp_length_m(&self) -> f32 {
        self.size("radius_m") * self.size("angle_deg").to_radians()
    }

    fn table_top(&self) -> TableTop {
        let optional = |name: &str| self.sizes.get(name).copied();
        TableTop::new(
            self.size("height_m"),
            optional("deck_m"),
            optional("end_height_m"),
            optional("upper_height_m"),
        )
    }

    /// How far along the course the piece reaches, in m.
    fn length_m(&self) -> f32 {
        match self.kind {
            PieceKind::Ramp | PieceKind::Kicker => self.ramp_length_m(),
            PieceKind::Halfpipe => self.size("length_m"),
            PieceKind::TableTop => self.table_top().length_m(),
            PieceKind::FlipPlate | PieceKind::KickPlate => KICK_PLATE_LENGTH_M,
            PieceKind::SlipperyPatch => self.size("length_m"),
        }
    }

    /// How far right of where it would else be centred the piece lies: a patch with a
    /// side keeps to that side, its inner edge on the line.
    fn side_shift_m(&self) -> f32 {
        match self.kind {
            PieceKind::SlipperyPatch => self
                .side
                .map_or(0.0, |side| side * self.size("width_m") / 2.0),
            _ => 0.0,
        }
    }

    /// The farthest from the piece's start a car at `speed_m_s` comes down, in m (0 for
    /// a half-pipe, which does not throw it). None for a patch, which is flat ground: the
    /// next piece may follow it as closely as the catalogue says. `car_mass_kg` is the
    /// design mass of pieces.json.
    fn landing_reach_m(&self, speed_m_s: f32, car_mass_kg: f32) -> Option<f32> {
        let flight_over_lip = |length_m: f32, angle_deg: f32, height_m: f32| {
            length_m + flight_distance_m(speed_m_s, angle_deg, height_m)
        };
        let reach_m = match self.kind {
            PieceKind::Ramp | PieceKind::Kicker => {
                let (length_m, angle_deg) = (self.ramp_length_m(), self.size("angle_deg"));
                let lip_m = ramp_lip_height_m(length_m, angle_deg);
                flight_over_lip(length_m, angle_deg, lip_m)
            }
            PieceKind::TableTop => {
                let height_m = self.size("height_m");
                let (length_m, angle_deg) = wall_ramp_dims(height_m);
                flight_over_lip(length_m, angle_deg, height_m)
            }
            PieceKind::FlipPlate | PieceKind::KickPlate => {
                let up_n_s = match self.preset {
                    Some(preset) => preset.impulse_n_s[1] * self.size("strength"),
                    None => self.size("impulse_up_n_s"),
                };
                let airtime_s = 2.0 * up_n_s / car_mass_kg / GRAVITY_M_S2;
                KICK_PLATE_LENGTH_M + speed_m_s * airtime_s
            }
            PieceKind::Halfpipe => 0.0,
            PieceKind::SlipperyPatch => return None,
        };
        Some(reach_m)
    }

    /// The course piece at `pos`, turned to `yaw_rad`.
    fn piece(&self, pos: [f32; 3], yaw_rad: f32) -> PieceSpec {
        let yaw = yaw_rad.to_degrees();
        let side = self.side.unwrap_or(1.0);
        match self.kind {
            PieceKind::Ramp => PieceSpec::Ramp {
                pos,
                yaw,
                length: self.ramp_length_m(),
                width: self.size("width_m"),
                angle_deg: self.size("angle_deg"),
                v_complete_min_m_s: 0.0,
            },
            PieceKind::Kicker => PieceSpec::Kicker {
                pos,
                yaw,
                length: self.ramp_length_m(),
                width: self.size("width_m"),
                angle_deg: self.size("angle_deg"),
                side: if side < 0.0 { Side::Left } else { Side::Right },
            },
            PieceKind::Halfpipe => PieceSpec::Halfpipe {
                pos,
                yaw,
                radius: self.size("radius_m"),
                length: self.size("length_m"),
            },
            PieceKind::TableTop => PieceSpec::Wall {
                pos,
                yaw,
                height: self.size("height_m"),
                with_ramp: true,
                deck_m: self.sizes.get("deck_m").copied(),
                end_height: self.sizes.get("end_height_m").copied(),
                upper_height: self.sizes.get("upper_height_m").copied(),
            },
            PieceKind::SlipperyPatch => PieceSpec::SlipperyPatch {
                pos,
                yaw,
                length: self.size("length_m"),
                width: self.size("width_m"),
                grip: self.size("grip"),
            },
            PieceKind::FlipPlate => {
                let strength = self.size("strength");
                let [impulse, angular] = self.preset.map_or([[0.0; 3]; 2], |preset| {
                    [preset.impulse_n_s, preset.angular_n_m_s]
                        .map(|values| turned(values.map(|value| value * strength), yaw_rad))
                });
                PieceSpec::KickPlate {
                    pos,
                    yaw,
                    impulse,
                    angular,
                }
            }
            PieceKind::KickPlate => {
                let up = self.size("impulse_up_n_s");
                let sideways = side * self.size("impulse_side_n_s");
                let roll = side * self.size("angular_roll_n_m_s");
                PieceSpec::KickPlate {
                    pos,
                    yaw,
                    impulse: turned([0.0, up, sideways], yaw_rad),
                    angular: turned([roll, 0.0, 0.0], yaw_rad),
                }
            }
        }
    }
}

/// The pieces laid so far, and the driver's line through them.
struct Layout {
    /// The end of the line (x, z), in m, and the heading there, in rad.
    at: [f32; 2],
    yaw_rad: f32,
    line_m: Vec<[f32; 2]>,
    pieces: Vec<PieceSpec>,
    /// Where the latest piece starts on the line, its heading and length, and how far past
    /// its start the car can land.
    latest_start: [f32; 2],
    latest_yaw_rad: f32,
    latest_length_m: f32,
    latest_reach_m: Option<f32>,
    /// −1 or 1: the side of the latest piece that had one.
    latest_side: f32,
}

impl Layout {
    fn new() -> Layout {
        Layout {
            at: [0.0, 0.0],
            yaw_rad: 0.0,
            line_m: vec![[0.0, 0.0]],
            pieces: Vec::new(),
            latest_start: [0.0, 0.0],
            latest_yaw_rad: 0.0,
            latest_length_m: 0.0,
            latest_reach_m: None,
            latest_side: 1.0,
        }
    }

    /// `gap_m`, or longer if the car could still be in the air there.
    fn clear_of_landing_m(&self, gap_m: f32, landing_margin_m: f32) -> f32 {
        self.latest_reach_m.map_or(gap_m, |reach_m| {
            gap_m.max(reach_m + landing_margin_m - self.latest_length_m)
        })
    }

    /// Lays `shape` as `entry` says, after a flat of `gap_m` unless it is beside the piece
    /// before.
    fn add(
        &mut self,
        entry: &PieceEntry,
        shape: &Shape,
        gap_m: f32,
        reach_m: Option<f32>,
        draws: &mut Draws,
    ) {
        if let Some(side) = shape.side {
            self.latest_side = side;
        }
        let turn_rad = entry
            .turn_deg
            .map_or(0.0, |range| draws.size(range).to_radians() * draws.sign());
        let offset_m = entry.offset_m.map_or(0.0, |range| {
            draws.size(range) * shape.side.unwrap_or_else(|| draws.sign())
        });
        let length_m = shape.length_m();
        if entry.beside {
            let across_m = offset_m + shape.side_shift_m();
            let pos = beside(self.latest_start, self.latest_yaw_rad, across_m);
            self.pieces.push(shape.piece(pos, self.latest_yaw_rad));
            self.latest_length_m = self.latest_length_m.max(length_m);
            self.latest_reach_m = match (self.latest_reach_m, reach_m) {
                (Some(before), Some(own)) => Some(before.max(own)),
                (before, own) => before.or(own),
            };
            self.at = moved(
                self.latest_start,
                directions(self.latest_yaw_rad).0,
                self.latest_length_m,
            );
            if let Some(end) = self.line_m.last_mut() {
                *end = self.at;
            }
            return;
        }
        let mut start = moved(self.at, directions(self.yaw_rad).0, gap_m);
        self.yaw_rad += turn_rad;
        if entry.follow {
            start = moved(start, directions(self.yaw_rad).1, offset_m);
        }
        let shift_m = if entry.follow { 0.0 } else { offset_m } + shape.side_shift_m();
        self.pieces
            .push(shape.piece(beside(start, self.yaw_rad, shift_m), self.yaw_rad));
        self.at = moved(start, directions(self.yaw_rad).0, length_m);
        self.line_m.extend([start, self.at]);
        self.latest_start = start;
        self.latest_yaw_rad = self.yaw_rad;
        self.latest_length_m = length_m;
        self.latest_reach_m = reach_m;
    }

    /// The floor around the line and the pieces, `margin_m` beyond them.
    fn bounds(&self, margin_m: f32) -> BoundsSpec {
        let pieces = self.pieces.iter().map(|piece| {
            let [x, _, z] = piece.position();
            [x, z]
        });
        let mut low = [0.0_f32; 2];
        let mut high = [0.0_f32; 2];
        for point in self.line_m.iter().copied().chain(pieces) {
            for axis in 0..2 {
                low[axis] = low[axis].min(point[axis]);
                high[axis] = high[axis].max(point[axis]);
            }
        }
        BoundsSpec {
            min: [low[0] - margin_m, BOUNDS_LOW_M, low[1] - margin_m],
            max: [high[0] + margin_m, BOUNDS_HIGH_M, high[1] + margin_m],
        }
    }
}

/// The point on the ground `offset_m` right of `point` for a heading of `yaw_rad`.
fn beside(point: [f32; 2], yaw_rad: f32, offset_m: f32) -> [f32; 3] {
    let [x, z] = moved(point, directions(yaw_rad).1, offset_m);
    [x, 0.0, z]
}

fn draw_shape<'a>(
    entry: &'a PieceEntry,
    obstacle_sizes: &Sizes,
    plates: Option<&'a FlipPlates>,
    latest_side: f32,
    draws: &mut Draws,
) -> Shape<'a> {
    let sizes = entry
        .merged_sizes(obstacle_sizes)
        .into_iter()
        .map(|(name, range)| (name, draws.size(range)))
        .collect();
    let side = entry.side.map(|rule| match rule {
        SideRule::Left => -1.0,
        SideRule::Right => 1.0,
        SideRule::Either => draws.sign(),
        SideRule::Opposite => -latest_side,
    });
    let preset = entry
        .preset
        .as_ref()
        .and_then(|wanted| plates?.presets.iter().find(|preset| preset.name == *wanted));
    Shape {
        kind: entry.kind,
        sizes,
        side,
        preset,
    }
}

/// Builds every piece of the catalogue at both ends of its sizes and refuses one the course
/// rules would refuse, naming it.
pub(crate) fn check_catalogue_pieces(catalogue: &Obstacles) -> Result<(), String> {
    // Each piece is built at the origin, so bounds around it are enough.
    let around_origin = BoundsSpec {
        min: [-1.0; 3],
        max: [1.0; 3],
    };
    for (id, obstacle) in &catalogue.obstacles {
        for (name, variation) in &obstacle.variations {
            for (index, entry) in variation.pieces.iter().enumerate() {
                for end in 0..2 {
                    let sizes = entry
                        .merged_sizes(&obstacle.sizes)
                        .into_iter()
                        .map(|(name, range)| (name, range[end]))
                        .collect();
                    let shape = Shape {
                        kind: entry.kind,
                        sizes,
                        side: None,
                        preset: None,
                    };
                    check_piece(index, &shape.piece([0.0; 3], 0.0), &around_origin).map_err(
                        |error| {
                            format!(
                                "obstacles.toml: {id}.variations.{name}: {}",
                                without_file(&error)
                            )
                        },
                    )?;
                }
            }
        }
    }
    Ok(())
}

fn without_file(error: &CourseError) -> String {
    let message = error.to_string();
    message
        .strip_prefix("course.json: ")
        .map_or(message.clone(), str::to_string)
}

fn refuse(problem: impl Into<String>) -> PlaceCarError {
    PlaceCarError::Scenario(problem.into())
}

/// The scenario of `seed` for `car` (the episode's car and ground, randomized or not).
/// Its wind, stuck nozzle and tank come from the catalogue's conditions, not from `car`.
pub fn generate_scenario(
    car: &EpisodeVariation,
    scenarios: &ScenariosConfig,
    seed: u64,
) -> Result<Scenario, PlaceCarError> {
    check_scenario_seed(seed).map_err(refuse)?;
    let catalogue = scenarios.obstacle_catalogue()?;
    let Some((id, obstacle, name, variation, mut draws)) = pick(catalogue, seed) else {
        return Err(refuse(
            "obstacles.toml: no obstacle is switched on with a variation and a chance above 0",
        ));
    };
    let generator = &catalogue.generator;
    let mixed = mix(catalogue, seed);
    let speed_m_s = Draws::new(seed, "scenario", generator.difficulty).size(
        generator
            .speed_m_s
            .map(|speed| speed.min(obstacle.top_speed_m_s)),
    );

    let mut car = car.clone();
    car.free_stuck_nozzle();
    if let Some(index) = mixed.stuck_nozzle {
        car.stick_nozzle(index);
    }
    if mixed.air_share.is_some() {
        car.mode.unlimited_air = false;
    }

    let pieces = scenarios.piece_catalog()?;
    let plates = pieces.flip_plates();
    // `with_obstacles_toml` checks this too, but the built-in catalogue skips that.
    catalogue
        .check_presets(plates.as_ref())
        .map_err(|error| refuse(error.to_string()))?;
    let design = pieces.design;
    let run_up_m = mixed.run_up_m.unwrap_or(generator.run_up_m);
    let mut layout = Layout::new();
    for (index, entry) in variation.pieces.iter().enumerate() {
        let shape = draw_shape(
            entry,
            &obstacle.sizes,
            plates.as_ref(),
            layout.latest_side,
            &mut draws,
        );
        let gap_m = match entry.gap_m {
            _ if index == 0 => run_up_m,
            Some(range) => layout.clear_of_landing_m(draws.size(range), design.landing_margin_m),
            None => 0.0,
        };
        let reach_m = shape.landing_reach_m(speed_m_s, design.car_mass_kg);
        layout.add(entry, &shape, gap_m, reach_m, &mut draws);
    }
    let run_out_m = layout.clear_of_landing_m(obstacle.run_out_m, design.landing_margin_m);
    let finish = moved(layout.at, directions(layout.yaw_rad).0, run_out_m);
    layout.line_m.push(finish);
    layout.pieces.push(PieceSpec::Finish {
        pos: [finish[0], 0.0, finish[1]],
        yaw: layout.yaw_rad.to_degrees(),
    });

    let start = start_of(&car, &mixed, generator.start_height_m, speed_m_s);
    let course = CourseSpec {
        name: format!("{id} {name} {seed}"),
        start: StartSpec {
            pos: [0.0, generator.start_height_m, 0.0],
            yaw: 0.0,
        },
        bounds: layout.bounds(generator.half_width_m),
        pieces: layout.pieces,
    };
    let bounds = course.bounds;
    for (index, piece) in course.pieces.iter().enumerate() {
        check_piece(index, piece, &bounds).map_err(|error| {
            refuse(format!(
                "obstacles.toml: {id}.variations.{name}, seed {seed}: {}",
                without_file(&error)
            ))
        })?;
    }

    let usable_share = scenarios.stage_d.time_use_fraction;
    let line_length_m: f32 = layout
        .line_m
        .windows(2)
        .map(|pair| (pair[1][0] - pair[0][0]).hypot(pair[1][1] - pair[0][1]))
        .sum();
    let time_limit_s = (line_length_m / speed_m_s / usable_share).max(generator.min_time_limit_s);
    Ok(Scenario {
        seed,
        obstacle: id.to_string(),
        variation: name.to_string(),
        conditions: mixed.names.clone(),
        difficulty: generator.difficulty,
        settings_hash: catalogue.hash.clone(),
        course,
        start,
        driver: ScenarioDriver {
            line_m: layout.line_m,
            speed_m_s,
        },
        time_limit_s,
        car_values: CarValues::of(&car),
        wind: wind_of(&mixed, scenarios),
        shoves: shoves_of(&mixed, &car, scenarios, seed)?,
    })
}

/// Rolling at `speed_m_s` from the course's start, beside the line, turned, tilted and
/// spinning as the conditions say.
fn start_of(
    car: &EpisodeVariation,
    mixed: &Mixed,
    start_height_m: f32,
    speed_m_s: f32,
) -> ScenarioStart {
    let (offset_m, yaw_rad) = mixed.off_centre.unwrap_or_default();
    let heading = Rotation::from_rotation_y(yaw_rad);
    let mut rotation = heading;
    let mut height_m = start_height_m;
    if let Some(spin) = mixed.spin {
        let axis = Vector::new(
            libm::cosf(spin.tilt_axis_rad),
            0.0,
            libm::sinf(spin.tilt_axis_rad),
        );
        rotation = Rotation::from_axis_angle(axis, spin.tilt_rad) * heading;
        // Lifted by as much as the farthest corner drops, so no start is in the ground.
        let [half_length_m, _, half_width_m] = car.vehicle.chassis.half_extents_m;
        height_m += half_length_m.hypot(half_width_m) * libm::sinf(spin.tilt_rad);
    }
    ScenarioStart {
        position_m: [0.0, height_m, offset_m],
        rotation_xyzw: rotation.to_array(),
        velocity_m_s: (heading * Vector::X * speed_m_s).to_array(),
        spin_rad_s: mixed.spin.map_or([0.0; 3], |spin| spin.spin_rad_s),
        air_kg: car.mode.tank_capacity_kg * mixed.air_share.unwrap_or(1.0),
    }
}

fn wind_of(mixed: &Mixed, scenarios: &ScenariosConfig) -> ScenarioWind {
    let (level, direction_yaw_rad) = match mixed.wind {
        Some((strength, direction)) => (scenarios.wind.storm.scaled(strength), direction),
        None => (WindLevelConfig::calm(), 0.0),
    };
    ScenarioWind {
        mean_speed_m_s: level.mean_speed_m_s,
        gust_std_m_s: level.gust_std_m_s,
        gust_time_constant_s: level.gust_time_constant_s,
        direction_yaw_rad,
    }
}

/// The shoves of `outside_forces`, at this condition's strength: one timed as a Stage E
/// knock, one in a flip and one before a touchdown.
fn shoves_of(
    mixed: &Mixed,
    car: &EpisodeVariation,
    scenarios: &ScenariosConfig,
    seed: u64,
) -> Result<Vec<Shove>, PlaceCarError> {
    let Some(strength) = mixed.shove_strength else {
        return Ok(Vec::new());
    };
    let Some(outside) = scenarios.outside_forces else {
        return Err(refuse(
            "obstacles.toml: shoves need [outside_forces] touchdown_lead_s in scenarios.toml",
        ));
    };
    let forces = OutsideForcesConfig {
        strength,
        wind: false,
        shoves: true,
        ..outside
    };
    let time_s = scenarios.stage_e.knock_time_s;
    let shoves = Shoves::draw(&forces, &car.vehicle, time_s, seed);
    Ok(shoves.pending().to_vec())
}

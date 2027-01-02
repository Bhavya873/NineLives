//! Every shape the stage G generator can build from configs/obstacles.toml, as the car
//! meets it, for `build/cpp/hard_hits --shapes` (docs/research/hard-hits.md).
//!
//! Each variation is drawn by the generator itself with gaps at their short end and with
//! every size, turn and offset of one piece (or of pieces side by side) at an end of its
//! range, in every combination. Those pieces are then cut out and moved so that it starts at x = 0 and the car
//! arrives along +X, as the driver's line does. Sideways, z = 0 is the piece's centre
//! line, or the foot of the halfpipe wall thrown at.
//!
//! The file does not depend on the obstacles' top speeds or on what is switched off.

use std::fmt::Write as _;
use std::sync::Arc;

use nl_rules::course::{CourseSpec, PieceSpec, Side};
use nl_rules::course_solids::course_solids;
use nl_rules::modes::{DEFAULT_MODES_TOML, ModesConfig};
use nl_rules::obstacles::{Obstacle, Obstacles, PieceEntry, PieceKind, Variation};
use nl_rules::provenance::text_hash;
use nl_rules::randomization::EpisodeVariation;
use nl_rules::scenario::{Scenario, TRAINING_SEEDS};
use nl_rules::scenario_gen::generate_scenario;
use nl_rules::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};

/// The speed the shapes are drawn at, the slowest tested: the generator lengthens a gap
/// that a faster car would fly over, so this keeps gaps shortest.
const DRAW_SPEED_M_S: f32 = 5.0;
/// Seeds drawn for each combination, enough for every side a seed can pick to come up.
const SEEDS: u64 = 64;
/// Coordinates are written to 0.1 mm and normals to 1e-6.
const POINT_SCALE: f64 = 1e4;
const NORMAL_SCALE: f64 = 1e6;
/// Two throws whose corners are all this close are one hit; pieces of one shape at
/// different places differ by rounding.
const SAME_POINT_M: f64 = 1e-3;
/// A normal leaning further along +X than this is left out: the car's own forward speed
/// would count as leaving that face.
const FORWARD_LEAN: f64 = 1e-6;
/// A top face that gains more height than this is a climb, in m.
const CLIMB_M: f64 = 1e-4;

type Point = [f64; 3];

/// One piece, or pieces side by side, thrown at.
#[derive(Debug, Clone, PartialEq)]
pub struct Throw {
    pub obstacle: String,
    pub variation: String,
    /// The pinned values, for reading the results.
    pub name: String,
    /// "slope" or "kicker": the attitudes of docs/research/hard-hits.md.
    pub attitudes: &'static str,
    /// 1, or -1 for a shape on the car's left, whose attitudes are mirrored.
    pub side: i8,
    /// Where the last climb starts, for table tops; 0 for other pieces.
    pub last_climb_m: f64,
    /// The corners of each convex hull, in m.
    pub hulls: Vec<Vec<Point>>,
    /// The upward normals of the faces the car can climb on to.
    pub normals: Vec<Point>,
    /// How many faces lean along +X and are left out of `normals`.
    pub dropped_normals: usize,
}

/// Every variation of the catalogue and every throw of it. Plates give no throws.
#[derive(Debug)]
pub struct Export {
    /// (obstacle, variation).
    pub variations: Vec<(String, String)>,
    pub throws: Vec<Throw>,
}

/// Draws every shape of the built-in obstacle catalogue.
pub fn export() -> Result<Export, String> {
    let catalogue = Obstacles::built_in()?;
    let scenarios = ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML)
        .map_err(|error| error.to_string())?;
    let vehicle =
        VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).map_err(|error| error.to_string())?;
    let modes =
        ModesConfig::from_toml_str(DEFAULT_MODES_TOML).map_err(|error| error.to_string())?;
    let car = EpisodeVariation::none(&vehicle, modes.realistic);

    let mut result = Export {
        variations: Vec::new(),
        throws: Vec::new(),
    };
    for (id, obstacle) in &catalogue.obstacles {
        for (name, variation) in &obstacle.variations {
            result.variations.push((id.clone(), name.clone()));
            let alone = alone(catalogue, id, name);
            let first = result.throws.len();
            for group in groups(variation) {
                for pinned in Pinned::every(&alone, id, name, group)? {
                    for throw in pinned.throws(&scenarios, &car)? {
                        if !result.throws[first..].iter().any(|old| same(old, &throw)) {
                            result.throws.push(throw);
                        }
                    }
                }
            }
        }
    }
    Ok(result)
}

/// The catalogue with only this variation, no condition, and the slowest speed.
fn alone(catalogue: &Obstacles, id: &str, variation: &str) -> Obstacles {
    let mut alone = catalogue.clone();
    alone.generator.speed_m_s = [DRAW_SPEED_M_S; 2];
    for condition in alone.conditions.values_mut() {
        condition.enabled = false;
    }
    alone.obstacles.retain(|other, _| other == id);
    for obstacle in alone.obstacles.values_mut() {
        obstacle.enabled = true;
        obstacle.chance = 1.0;
        obstacle.top_speed_m_s = DRAW_SPEED_M_S;
        obstacle.variations.retain(|other, _| other == variation);
        for variation in obstacle.variations.values_mut() {
            variation.enabled = true;
            variation.chance = 1.0;
            for gap_m in variation.pieces.iter_mut().filter_map(|p| p.gap_m.as_mut()) {
                *gap_m = [gap_m[1]; 2];
            }
        }
    }
    alone
}

/// The runs of pieces the car meets together: a piece and those beside it.
fn groups(variation: &Variation) -> Vec<std::ops::Range<usize>> {
    let mut groups: Vec<std::ops::Range<usize>> = Vec::new();
    for (index, piece) in variation.pieces.iter().enumerate() {
        match groups.last_mut() {
            Some(group) if piece.beside => group.end = index + 1,
            _ => groups.push(index..index + 1),
        }
    }
    groups
}

/// One range of a piece that has two different ends.
#[derive(Debug, Clone)]
enum Open {
    Size(String),
    Turn,
    Offset,
}

impl Open {
    fn range<'a>(&self, piece: &'a mut PieceEntry) -> Option<&'a mut [f32; 2]> {
        match self {
            Open::Size(name) => piece.sizes.get_mut(name),
            Open::Turn => piece.turn_deg.as_mut(),
            Open::Offset => piece.offset_m.as_mut(),
        }
    }

    fn name(&self) -> &str {
        match self {
            Open::Size(name) => name,
            Open::Turn => "turn_deg",
            Open::Offset => "offset_m",
        }
    }
}

/// Gives the piece its own copy of the obstacle's sizes, and lists its open ranges.
fn open_ranges(piece: &mut PieceEntry, obstacle: &Obstacle) -> Vec<Open> {
    for (name, range) in &obstacle.sizes {
        piece.sizes.entry(name.clone()).or_insert(*range);
    }
    let open = |range: &[f32; 2]| range[0] != range[1];
    let mut found: Vec<Open> = piece
        .sizes
        .iter()
        .filter(|(_, range)| open(range))
        .map(|(name, _)| Open::Size(name.clone()))
        .collect();
    if piece.turn_deg.as_ref().is_some_and(open) {
        found.push(Open::Turn);
    }
    if piece.offset_m.as_ref().is_some_and(open) {
        found.push(Open::Offset);
    }
    found
}

/// A catalogue of one variation with one group's ranges pinned to ends, and the other
/// pieces' to their easy ends.
struct Pinned {
    catalogue: Obstacles,
    id: String,
    variation: String,
    group: std::ops::Range<usize>,
    label: String,
}

impl Pinned {
    /// Every combination of ends of the group's open ranges.
    fn every(
        alone: &Obstacles,
        id: &str,
        variation: &str,
        group: std::ops::Range<usize>,
    ) -> Result<Vec<Pinned>, String> {
        let missing = || format!("{id}.variations.{variation} is not in the catalogue");
        let mut base = alone.clone();
        let obstacle = base.obstacles.get_mut(id).ok_or_else(missing)?;
        let shared = obstacle.clone();
        let pieces = &mut obstacle
            .variations
            .get_mut(variation)
            .ok_or_else(missing)?
            .pieces;
        // The obstacle's sizes move into each piece, so each can be pinned apart.
        let open: Vec<(usize, Open)> = pieces
            .iter_mut()
            .enumerate()
            .flat_map(|(index, piece)| {
                open_ranges(piece, &shared)
                    .into_iter()
                    .map(move |range| (index, range))
            })
            .collect();
        obstacle.sizes.clear();
        let (open, others): (Vec<_>, Vec<_>) = open
            .into_iter()
            .partition(|(index, _)| group.contains(index));
        for (index, range) in &others {
            let found = range.range(&mut pieces[*index]).ok_or_else(missing)?;
            *found = [found[0]; 2];
        }

        (0..1_usize << open.len())
            .map(|ends| {
                let mut catalogue = base.clone();
                let pieces = &mut catalogue
                    .obstacles
                    .get_mut(id)
                    .and_then(|obstacle| obstacle.variations.get_mut(variation))
                    .ok_or_else(missing)?
                    .pieces;
                let mut label = Vec::new();
                for (bit, (index, range)) in open.iter().enumerate() {
                    let found = range.range(&mut pieces[*index]).ok_or_else(missing)?;
                    let value = found[(ends >> bit) & 1];
                    *found = [value; 2];
                    label.push(format!("{}:{}={value}", index + 1, range.name()));
                }
                Ok(Pinned {
                    catalogue,
                    id: id.to_string(),
                    variation: variation.to_string(),
                    group: group.clone(),
                    label: label.join(" "),
                })
            })
            .collect()
    }

    /// The group's throws, over every seed.
    fn throws(
        &self,
        scenarios: &ScenariosConfig,
        car: &EpisodeVariation,
    ) -> Result<Vec<Throw>, String> {
        let mut config = scenarios.clone();
        config.obstacles = Some(Arc::new(self.catalogue.clone()));
        let pieces = &self.catalogue.obstacles[&self.id].variations[&self.variation].pieces;
        let mut throws = Vec::new();
        for seed in TRAINING_SEEDS.start..TRAINING_SEEDS.start + SEEDS {
            let scenario =
                generate_scenario(car, &config, seed).map_err(|error| error.to_string())?;
            throws.extend(self.throws_of(&scenario, pieces)?);
        }
        Ok(throws)
    }

    /// One throw for each side of the group of `scenario` with solids.
    fn throws_of(&self, scenario: &Scenario, entries: &[PieceEntry]) -> Result<Vec<Throw>, String> {
        // Left before right, so a pair is one shape whichever side was laid first.
        let mut placed = scenario.course.pieces[self.group.clone()].to_vec();
        placed.sort_by_key(kicker_side);
        let hulls = hulls_of(&scenario.course, &placed)?;
        if hulls.is_empty() {
            return Ok(Vec::new());
        }
        let heading_rad = arriving_heading_rad(scenario, entries, self.group.start)?;
        let kind = entries[self.group.start].kind;
        let sides = match kind {
            PieceKind::Halfpipe => vec![-1, 1],
            PieceKind::Kicker => placed.iter().filter_map(kicker_side).collect(),
            _ => vec![1],
        };
        sides
            .into_iter()
            .map(|side| self.throw(side, kind, &placed[0], &hulls, heading_rad))
            .collect()
    }

    fn throw(
        &self,
        side: i8,
        kind: PieceKind,
        piece: &PieceSpec,
        hulls: &[Vec<[f32; 3]>],
        heading_rad: f64,
    ) -> Result<Throw, String> {
        let frame = Frame::of(piece)?;
        let local: Vec<Vec<Point>> = hulls
            .iter()
            .map(|hull| hull.iter().map(|point| frame.local(*point)).collect())
            .collect();
        // A halfpipe's walls stand either side of its centre; only one is thrown at.
        let wall_foot_m = if kind == PieceKind::Halfpipe {
            local
                .iter()
                .flatten()
                .map(|point| point[2].abs())
                .fold(f64::INFINITY, f64::min)
                * f64::from(side)
        } else {
            0.0
        };
        let origin = frame.world([0.0, 0.0, wall_foot_m]);
        let arriving = Frame {
            origin,
            yaw_rad: heading_rad,
        };
        let mut throw = Throw {
            obstacle: self.id.clone(),
            variation: self.variation.clone(),
            name: format!("{} side {side}", self.label),
            attitudes: match kind {
                PieceKind::Kicker | PieceKind::Halfpipe => "kicker",
                _ => "slope",
            },
            side,
            last_climb_m: 0.0,
            hulls: Vec::new(),
            normals: Vec::new(),
            dropped_normals: 0,
        };
        for (hull, own) in hulls.iter().zip(&local) {
            let moved: Vec<Point> = hull.iter().map(|point| arriving.local(*point)).collect();
            let normal = top_normal(&moved)?;
            throw.hulls.push(
                moved
                    .iter()
                    .map(|p| rounded_point(*p, POINT_SCALE))
                    .collect(),
            );
            let other_wall = kind == PieceKind::Halfpipe
                && own.iter().map(|p| p[2]).sum::<f64>() * wall_foot_m < 0.0;
            if other_wall {
                continue;
            }
            if normal[0] > FORWARD_LEAN {
                throw.dropped_normals += 1;
            } else {
                throw.normals.push(rounded_point(normal, NORMAL_SCALE));
            }
        }
        if kind == PieceKind::TableTop {
            throw.last_climb_m = rounded(last_climb_m(&local)?, POINT_SCALE);
        }
        Ok(throw)
    }
}

/// The generator's own solids of `pieces`, which are part of `course`.
fn hulls_of(course: &CourseSpec, pieces: &[PieceSpec]) -> Result<Vec<Vec<[f32; 3]>>, String> {
    let alone = CourseSpec {
        pieces: pieces.to_vec(),
        ..course.clone()
    };
    let solids = course_solids(&alone).map_err(|error| error.to_string())?;
    if !solids.boxes.is_empty() {
        return Err("a piece with box solids cannot be exported yet".to_string());
    }
    Ok(solids.hulls)
}

/// The heading of the driver's line where it reaches the group at `first`. Each piece that
/// is not beside another adds its start and end to the line.
fn arriving_heading_rad(
    scenario: &Scenario,
    entries: &[PieceEntry],
    first: usize,
) -> Result<f64, String> {
    let before = entries[..first]
        .iter()
        .filter(|piece| !piece.beside)
        .count();
    let Some([from, to]) = scenario.driver.line_m.get(2 * before..2 * before + 2) else {
        return Err("the driver's line does not reach every piece".to_string());
    };
    let (dx, dz) = (f64::from(to[0] - from[0]), f64::from(to[1] - from[1]));
    Ok(libm::atan2(-dz, dx))
}

fn kicker_side(piece: &PieceSpec) -> Option<i8> {
    match piece {
        PieceSpec::Kicker {
            side: Side::Left, ..
        } => Some(-1),
        PieceSpec::Kicker {
            side: Side::Right, ..
        } => Some(1),
        _ => None,
    }
}

/// A point on the ground and a heading; yaw turns about +Y, as the course's does.
struct Frame {
    origin: Point,
    yaw_rad: f64,
}

impl Frame {
    fn of(piece: &PieceSpec) -> Result<Frame, String> {
        let yaw_deg = match *piece {
            PieceSpec::Ramp { yaw, .. }
            | PieceSpec::Kicker { yaw, .. }
            | PieceSpec::Halfpipe { yaw, .. }
            | PieceSpec::Wall { yaw, .. } => yaw,
            _ => return Err(format!("no heading is read for {piece:?}")),
        };
        Ok(Frame {
            origin: piece.position().map(f64::from),
            yaw_rad: f64::from(yaw_deg).to_radians(),
        })
    }

    /// A world point in this frame: x forward, z right.
    fn local(&self, point: [f32; 3]) -> Point {
        let (sin, cos) = (libm::sin(self.yaw_rad), libm::cos(self.yaw_rad));
        let dx = f64::from(point[0]) - self.origin[0];
        let dz = f64::from(point[2]) - self.origin[2];
        [
            dx * cos - dz * sin,
            f64::from(point[1]),
            dx * sin + dz * cos,
        ]
    }

    /// A point of this frame in the world.
    fn world(&self, [x, y, z]: Point) -> Point {
        let (sin, cos) = (libm::sin(self.yaw_rad), libm::cos(self.yaw_rad));
        [
            self.origin[0] + x * cos + z * sin,
            y,
            self.origin[2] - x * sin + z * cos,
        ]
    }
}

/// The corners of a course solid's top face: of an extruded segment (8 points: a quad at
/// each end, its last two corners on top) or of a twisted prism (6 points: top first).
fn top_face(hull: &[Point]) -> Result<[Point; 3], String> {
    match hull.len() {
        8 => Ok([hull[3], hull[2], hull[6]]),
        6 => Ok([hull[0], hull[1], hull[2]]),
        count => Err(format!("a solid of {count} points cannot be exported yet")),
    }
}

/// The unit normal of the hull's top face, pointing out of the hull.
fn top_normal(hull: &[Point]) -> Result<Point, String> {
    let [a, b, c] = top_face(hull)?;
    let u: Point = std::array::from_fn(|i| b[i] - a[i]);
    let v: Point = std::array::from_fn(|i| c[i] - a[i]);
    let cross = [
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    ];
    let outwards: f64 = (0..3)
        .map(|i| {
            let centre = hull.iter().map(|point| point[i]).sum::<f64>() / hull.len() as f64;
            cross[i] * ((a[i] + b[i] + c[i]) / 3.0 - centre)
        })
        .sum();
    let length = cross.iter().map(|x| x * x).sum::<f64>().sqrt();
    if length <= 0.0 {
        return Err("a solid has a face with no area".to_string());
    }
    Ok(cross.map(|x| x / length.copysign(outwards)))
}

/// Where the last run of rising top faces starts, along the piece. `hulls` are extruded
/// segments in order along it, in its own frame.
fn last_climb_m(hulls: &[Vec<Point>]) -> Result<f64, String> {
    let mut start_m = 0.0;
    let mut climbing = false;
    for hull in hulls {
        let [low, high, _] = top_face(hull)?;
        // Corners 3 and 2 are the segment's two ends along the piece.
        let rises = high[1] - low[1] > CLIMB_M;
        if rises && !climbing {
            start_m = low[0];
        }
        climbing = rises;
    }
    Ok(start_m)
}

fn rounded(value: f64, scale: f64) -> f64 {
    // Adding 0 turns -0 into 0.
    (value * scale).round() / scale + 0.0
}

fn rounded_point(point: Point, scale: f64) -> Point {
    point.map(|value| rounded(value, scale))
}

/// Whether two throws of one variation are the same hit.
fn same(a: &Throw, b: &Throw) -> bool {
    let close = |a: &[Point], b: &[Point]| {
        a.len() == b.len()
            && a.iter()
                .flatten()
                .zip(b.iter().flatten())
                .all(|(a, b)| (a - b).abs() <= SAME_POINT_M)
    };
    a.side == b.side
        && close(&a.normals, &b.normals)
        && a.hulls.len() == b.hulls.len()
        && a.hulls.iter().zip(&b.hulls).all(|(a, b)| close(a, b))
        && (a.last_climb_m - b.last_climb_m).abs() <= SAME_POINT_M
}

fn points(points: &[Point]) -> String {
    let rows: Vec<String> = points
        .iter()
        .map(|[x, y, z]| format!("[{x}, {y}, {z}]"))
        .collect();
    format!("[{}]", rows.join(", "))
}

/// The file `build/cpp/hard_hits --shapes` reads, headed by the fingerprint of the rest.
pub fn to_toml(export: &Export) -> String {
    let mut body = String::new();
    for (obstacle, variation) in &export.variations {
        // Writing to a String cannot fail.
        let _ = write!(
            body,
            "\n[[variations]]\nobstacle = \"{obstacle}\"\nvariation = \"{variation}\"\n"
        );
    }
    for throw in &export.throws {
        let hulls: Vec<String> = throw.hulls.iter().map(|hull| points(hull)).collect();
        let _ = write!(
            body,
            "\n[[throws]]\nobstacle = \"{}\"\nvariation = \"{}\"\nname = \"{}\"\n\
             attitudes = \"{}\"\nside = {}\nlast_climb_m = {}\ndropped_normals = {}\n\
             hulls = [{}]\nnormals = {}\n",
            throw.obstacle,
            throw.variation,
            throw.name,
            throw.attitudes,
            throw.side,
            throw.last_climb_m,
            throw.dropped_normals,
            hulls.join(", "),
            points(&throw.normals),
        );
    }
    format!(
        "version = 1\nshapes_hash = \"{}\"\n{body}",
        shapes_hash(&body)
    )
}

fn shapes_hash(body: &str) -> String {
    text_hash(&[body])
}

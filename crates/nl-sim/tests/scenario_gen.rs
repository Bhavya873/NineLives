//! The stage G generator and its saved file: what appears, what difficulty changes, that
//! the random streams are independent, which seeds are refused and which fields.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

mod common;

use std::collections::BTreeSet;

use common::{realistic, scenarios, vehicle};
use nl_rules::conventions::{NOZZLE_COUNT, PHYSICS_HZ};
use nl_rules::course::{PieceSpec, Side};
use nl_rules::course_gen::DEFAULT_PIECES_JSON;
use nl_rules::math::Vector;
use nl_rules::modes::ModesConfig;
use nl_rules::obstacles::{DEFAULT_OBSTACLES_TOML, Obstacles};
use nl_rules::outside_forces::{Shove, Trigger};
use nl_rules::randomization::EpisodeVariation;
use nl_rules::scenario::{
    Scenario, ScenarioFile, TRAINING_SEEDS, VALIDATION_SEEDS, check_scenario_seed, training_seed,
};
use nl_rules::scenario_gen::generate_scenario;
use nl_rules::scenario_verdict::{ScenarioVerdict, judge_scenario};
use nl_rules::scenarios::{ScenariosConfig, Stage};
use nl_rules::vehicle_config::VehicleConfig;
use nl_sim::episode::Episode;
use serde_json::{Value, json};

const FIRST_SEED: u64 = TRAINING_SEEDS.start;

/// `DEFAULT_OBSTACLES_TOML` with the first `from` after the line `[table]` made `to`.
fn edited(text: &str, table: &str, from: &str, to: &str) -> String {
    let header = format!("\n[{table}]\n");
    let at = text.find(&header).unwrap() + header.len();
    let found = at + text[at..].find(from).unwrap();
    format!("{}{to}{}", &text[..found], &text[found + from.len()..])
}

fn with_catalogue(text: &str) -> ScenariosConfig {
    scenarios().with_obstacles_toml(text).unwrap()
}

fn generate(config: &ScenariosConfig, seed: u64) -> Scenario {
    let car = EpisodeVariation::none(&vehicle(), realistic());
    generate_scenario(&car, config, seed).unwrap()
}

fn many(config: &ScenariosConfig, count: u64) -> Vec<Scenario> {
    (FIRST_SEED..FIRST_SEED + count)
        .map(|seed| generate(config, seed))
        .collect()
}

/// A scenario without the fingerprint of the settings it was drawn with.
fn unsigned(mut scenario: Scenario) -> Scenario {
    scenario.settings_hash.clear();
    scenario
}

fn variations(scenarios: &[Scenario]) -> BTreeSet<String> {
    scenarios
        .iter()
        .map(|s| format!("{}/{}", s.obstacle, s.variation))
        .collect()
}

#[test]
fn every_obstacle_variation_and_condition_appears() {
    let catalogue = Obstacles::from_toml_str(DEFAULT_OBSTACLES_TOML).unwrap();
    let drawn = many(&scenarios(), 2000);

    let expected: BTreeSet<String> = catalogue
        .obstacles
        .iter()
        .flat_map(|(id, obstacle)| {
            obstacle
                .variations
                .iter()
                .filter(|(_, variation)| variation.chance > 0.0)
                .map(move |(name, _)| format!("{id}/{name}"))
        })
        .collect();
    assert_eq!(variations(&drawn), expected);
    assert_eq!(catalogue.obstacles.len(), 8);

    let conditions: BTreeSet<&str> = drawn
        .iter()
        .flat_map(|s| s.conditions.iter().map(String::as_str))
        .collect();
    let all: BTreeSet<&str> = catalogue
        .conditions
        .keys()
        .map(|kind| kind.name())
        .collect();
    assert_eq!(conditions, all);
    assert!(drawn.iter().any(|s| s.conditions.is_empty()));
}

#[test]
fn low_air_and_a_stuck_nozzle_are_set_exactly_where_a_scenario_names_them() {
    let (mut low_air, mut stuck) = (0, 0);

    for scenario in many(&scenarios(), 2000) {
        let named = |wanted: &str| scenario.conditions.iter().any(|name| name == wanted);
        let car = &scenario.car_values;
        let share = scenario.start.air_kg / car.tank_capacity_kg;
        if named("low_air") {
            low_air += 1;
            assert!(
                (0.2..=0.5).contains(&share),
                "seed {}: {share}",
                scenario.seed
            );
            assert!(!car.unlimited_air, "seed {}", scenario.seed);
        } else {
            assert_eq!(share, 1.0, "seed {}", scenario.seed);
        }
        assert_eq!(
            car.stuck_nozzle.is_some(),
            named("stuck_nozzle"),
            "seed {}",
            scenario.seed
        );
        if let Some((nozzle, healthy_n)) = &car.stuck_nozzle {
            stuck += 1;
            assert_eq!(car.max_force_n[nozzle], 0.0, "seed {}", scenario.seed);
            assert!(*healthy_n > 0.0, "seed {}", scenario.seed);
        }
    }
    assert!(low_air > 200 && stuck > 100, "{low_air} {stuck}");
}

#[test]
fn a_flip_plate_whose_preset_the_pieces_lack_is_an_error() {
    let renamed = DEFAULT_PIECES_JSON.replace("\"front_flip\"", "\"nose_flip\"");
    // Without `with_obstacles_toml`, which checks the presets itself.
    let config = scenarios().with_pieces_json(&renamed).unwrap();
    let car = EpisodeVariation::none(&vehicle(), realistic());

    let error = generate_scenario(&car, &config, FIRST_SEED).unwrap_err();

    assert!(error.to_string().contains("\"front_flip\""), "{error}");
}

#[test]
fn every_flip_plate_preset_has_a_variation() {
    let catalogue = Obstacles::from_toml_str(DEFAULT_OBSTACLES_TOML).unwrap();
    let pieces: Value = serde_json::from_str(DEFAULT_PIECES_JSON).unwrap();

    let presets: BTreeSet<&str> = pieces["pieces"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(|piece| piece["presets"].as_array())
        .flatten()
        .map(|preset| preset["name"].as_str().unwrap())
        .collect();
    let used: BTreeSet<&str> = catalogue.obstacles["flip_plate"]
        .variations
        .values()
        .flat_map(|variation| &variation.pieces)
        .filter_map(|piece| piece.preset.as_deref())
        .collect();

    assert!(!presets.is_empty());
    assert_eq!(used, presets);
}

#[test]
fn a_variation_with_no_chance_appears_once_it_has_one() {
    assert!(!variations(&many(&scenarios(), 500)).contains("flip_plate/flat_spin"));

    let on = edited(
        DEFAULT_OBSTACLES_TOML,
        "flip_plate.variations.flat_spin",
        "chance = 0.0",
        "chance = 1.0",
    );

    assert!(variations(&many(&with_catalogue(&on), 500)).contains("flip_plate/flat_spin"));
}

/// The sizes that "harder" makes larger, by scenario.
fn hardness(scenario: &Scenario) -> Vec<f32> {
    let mut sizes = vec![scenario.driver.speed_m_s];
    sizes.push(
        scenario
            .start
            .spin_rad_s
            .iter()
            .map(|w| w * w)
            .sum::<f32>()
            .sqrt(),
    );
    for piece in &scenario.course.pieces {
        match *piece {
            PieceSpec::Ramp { angle_deg, .. } => sizes.push(angle_deg),
            PieceSpec::Kicker { angle_deg, .. } => sizes.push(angle_deg),
            PieceSpec::Halfpipe { length, .. } => sizes.push(length),
            PieceSpec::Wall { height, .. } => sizes.push(height),
            // Harder is longer, wider and gripping less.
            PieceSpec::SlipperyPatch {
                length,
                width,
                grip,
                ..
            } => sizes.extend([length, width, -grip]),
            PieceSpec::KickPlate {
                impulse, angular, ..
            } => sizes.extend(impulse.into_iter().chain(angular).map(f32::abs)),
            _ => {}
        }
    }
    sizes
}

#[test]
fn sizes_and_spins_grow_with_difficulty() {
    let at = |difficulty: &str| {
        let text = DEFAULT_OBSTACLES_TOML.replace("difficulty = 1.0", difficulty);
        many(&with_catalogue(&text), 300)
    };
    let (easy, middle, hard) = (
        at("difficulty = 0.0"),
        at("difficulty = 0.5"),
        at("difficulty = 1.0"),
    );

    let mut grown = 0;
    let mut spins_grown = 0;
    for ((easy, middle), hard) in easy.iter().zip(&middle).zip(&hard) {
        assert_eq!(easy.variation, hard.variation, "seed {}", easy.seed);
        let (low, half, high) = (hardness(easy), hardness(middle), hardness(hard));
        for ((low, half), high) in low.iter().zip(&half).zip(&high) {
            assert!(
                *low <= *half + 1e-4 && *half <= *high + 1e-4,
                "seed {}: {low} {half} {high}",
                easy.seed
            );
        }
        grown += usize::from(high.iter().sum::<f32>() > low.iter().sum::<f32>() + 0.1);
        spins_grown += usize::from(high[1] > low[1] + 0.01);
    }
    assert!(grown > 250, "{grown}");
    assert!(spins_grown > 20, "{spins_grown}");
}

#[test]
fn switching_an_obstacle_off_moves_no_draw_of_the_others() {
    for id in ["ramp", "slippery_patch", "split_grip_road"] {
        let off = edited(
            DEFAULT_OBSTACLES_TOML,
            id,
            "enabled = true",
            "enabled = false",
        );
        let changed = with_catalogue(&off);
        let mut moved = 0;

        for before in many(&scenarios(), 400) {
            let after = generate(&changed, before.seed);
            assert_ne!(after.obstacle, id);
            if before.obstacle == id {
                moved += 1;
            } else {
                assert_eq!(unsigned(after), unsigned(before));
            }
        }
        assert!(moved > 0, "{id}");
    }
}

#[test]
fn a_variations_chance_moves_no_size_drawn_for_the_others() {
    let heavier = edited(
        DEFAULT_OBSTACLES_TOML,
        "ramp.variations.turned",
        "chance = 1.0",
        "chance = 5.0",
    );
    let changed = with_catalogue(&heavier);
    let mut moved = 0;

    for before in many(&scenarios(), 600) {
        let after = generate(&changed, before.seed);
        assert_eq!(after.obstacle, before.obstacle);
        if after.variation == before.variation {
            assert_eq!(unsigned(after), unsigned(before));
        } else {
            assert_eq!(after.variation, "turned");
            moved += 1;
        }
    }
    assert!(moved > 0);
}

#[test]
fn a_variation_switched_off_never_appears_and_moves_no_draw_of_the_others() {
    let off = edited(
        DEFAULT_OBSTACLES_TOML,
        "ramp.variations.turned",
        "enabled = true",
        "enabled = false",
    );
    let changed = with_catalogue(&off);
    let mut moved = 0;

    for before in many(&scenarios(), 600) {
        let after = generate(&changed, before.seed);
        assert_eq!(after.obstacle, before.obstacle);
        assert_ne!(after.variation, "turned");
        if before.variation == "turned" {
            moved += 1;
        } else {
            assert_eq!(unsigned(after), unsigned(before));
        }
    }
    assert!(moved > 0);
}

#[test]
fn an_obstacle_with_every_variation_off_never_appears() {
    let off = ["up", "sideways", "two"].iter().fold(
        DEFAULT_OBSTACLES_TOML.to_string(),
        |text, variation| {
            let table = format!("kick_plate.variations.{variation}");
            edited(&text, &table, "enabled = true", "enabled = false")
        },
    );
    let changed = with_catalogue(&off);

    for before in many(&scenarios(), 400) {
        let after = generate(&changed, before.seed);
        assert_ne!(after.obstacle, "kick_plate");
        if before.obstacle != "kick_plate" {
            assert_eq!(unsigned(after), unsigned(before));
        }
    }
}

#[test]
fn an_obstacles_chance_moves_no_size_drawn_for_the_others() {
    let heavier = edited(
        DEFAULT_OBSTACLES_TOML,
        "ramp",
        "chance = 1.0",
        "chance = 5.0",
    );
    let changed = with_catalogue(&heavier);
    let mut moved = 0;

    for before in many(&scenarios(), 600) {
        let after = generate(&changed, before.seed);
        if after.obstacle == before.obstacle {
            assert_eq!(unsigned(after), unsigned(before));
        } else {
            assert_eq!(after.obstacle, "ramp");
            moved += 1;
        }
    }
    assert!(moved > 0);
}

#[test]
fn switching_a_condition_off_changes_only_what_it_set() {
    let off = edited(
        DEFAULT_OBSTACLES_TOML,
        "conditions.wind",
        "enabled = true",
        "enabled = false",
    );
    let changed = with_catalogue(&off);
    let mut windy = 0;

    for mut before in many(&scenarios(), 300) {
        let after = generate(&changed, before.seed);
        windy += usize::from(before.conditions.iter().any(|name| name == "wind"));
        before.conditions.retain(|name| name != "wind");
        before.wind = after.wind;
        assert_eq!(after.wind.mean_speed_m_s, 0.0);
        assert_eq!(unsigned(after), unsigned(before));
    }
    assert!(windy > 30, "{windy}");
}

#[test]
fn no_scenario_is_faster_than_its_obstacles_top_speed() {
    let catalogue = Obstacles::from_toml_str(DEFAULT_OBSTACLES_TOML).unwrap();

    for scenario in many(&scenarios(), 2000) {
        let top = catalogue.obstacles[&scenario.obstacle].top_speed_m_s;
        let [x, y, z] = scenario.start.velocity_m_s;
        let speed = (x * x + y * y + z * z).sqrt();
        assert!(
            scenario.driver.speed_m_s <= top && speed <= top + 1e-3,
            "seed {}: {speed} m/s over {top}",
            scenario.seed
        );
    }
}

#[test]
fn only_training_and_validation_seeds_make_scenarios() {
    let car = EpisodeVariation::none(&vehicle(), realistic());
    for seed in [10_000_000, 19_999_999, 20_000_000, 29_999_999] {
        assert!(check_scenario_seed(seed).is_ok(), "{seed}");
        assert_eq!(generate(&scenarios(), seed).seed, seed);
    }
    for (seed, why) in [
        (0, "older test seed"),
        (9_999_999, "older test seed"),
        (30_000_000, "exam"),
        (u64::MAX, "exam"),
    ] {
        let error = generate_scenario(&car, &scenarios(), seed).unwrap_err();
        assert!(error.to_string().contains(why), "{seed}: {error}");
    }
}

#[test]
fn every_trainer_draw_maps_into_the_training_block() {
    let draws = [
        0,
        1,
        9_999_999,
        10_000_000,
        29_999_999,
        30_000_000,
        u64::MAX,
    ];
    for drawn in draws {
        assert!(TRAINING_SEEDS.contains(&training_seed(drawn)), "{drawn}");
        assert!(!VALIDATION_SEEDS.contains(&training_seed(drawn)));
    }
    assert_ne!(training_seed(1), training_seed(2));
}

fn file_of(scenario: Scenario) -> ScenarioFile {
    ScenarioFile {
        car: "current".to_string(),
        mode: "realistic".to_string(),
        scenario,
    }
}

#[test]
fn a_saved_scenario_reads_back_as_it_was_and_starts_an_episode() {
    let config = scenarios();
    for scenario in many(&config, 200) {
        let file = file_of(scenario);

        let read = ScenarioFile::from_json_str(&file.to_json().unwrap()).unwrap();

        assert_eq!(read, file, "seed {}", file.scenario.seed);
        let episode =
            Episode::from_scenario(&vehicle(), realistic(), &config, &read.scenario).unwrap();
        assert_eq!(episode.result().seed, file.scenario.seed);
        assert_eq!(episode.result().obstacle, Some(file.scenario.obstacle));
    }
}

#[test]
fn a_file_states_the_length_of_the_physics_step_its_shoves_count() {
    let file = file_of(generate(&scenarios(), FIRST_SEED));

    let text: Value = serde_json::from_str(&file.to_json().unwrap()).unwrap();

    assert_eq!(PHYSICS_HZ, 120);
    assert_eq!(text["units"]["time"], "s, and steps of 1/120 s");
}

#[test]
fn a_bad_field_is_refused_by_name() {
    let file = file_of(generate(&scenarios(), FIRST_SEED));
    let good: Value = serde_json::from_str(&file.to_json().unwrap()).unwrap();
    let cases: [(&str, Value, &str); 17] = [
        ("/version", json!(2), "version"),
        ("/units/length", json!("ft"), "units"),
        ("/seed", json!(30_000_000), "seed"),
        ("/car", json!(3), "car"),
        ("/start/position_m", json!([0.0, 1.0]), "start.position_m"),
        (
            "/start/position_m",
            json!([0.0, 1.0, 900.0]),
            "start.position_m",
        ),
        (
            "/start/rotation_xyzw",
            json!([1.0, 1.0, 0.0, 0.0]),
            "start.rotation_xyzw",
        ),
        ("/start/air_kg", json!(-1.0), "start.air_kg"),
        ("/start/air_kg", json!(500.0), "start.air_kg"),
        ("/course/pieces", json!([]), "course.pieces"),
        ("/driver/speed_m_s", json!(0.0), "driver.speed_m_s"),
        ("/driver/line_m", json!([[0.0, 0.0]]), "driver.line_m"),
        ("/time_limit_s", json!(601.0), "time_limit_s"),
        ("/car_values/mass_kg", json!(-5.0), "car_values.mass_kg"),
        ("/wind/mean_speed_m_s", json!("calm"), "wind.mean_speed_m_s"),
        ("/course/pieces/0/type", json!("trampoline"), "course"),
        ("/shoves", json!(5), "shoves"),
    ];
    for (pointer, value, field) in cases {
        let mut bad = good.clone();
        *bad.pointer_mut(pointer).unwrap() = value;

        let error = ScenarioFile::from_json_str(&bad.to_string()).unwrap_err();

        let message = error.to_string();
        assert!(
            message.starts_with("scenario.json: ") && message.contains(field),
            "{pointer}: {message}"
        );
    }
}

#[test]
fn an_unknown_or_missing_field_is_refused_by_name() {
    let file = file_of(generate(&scenarios(), FIRST_SEED));
    let good: Value = serde_json::from_str(&file.to_json().unwrap()).unwrap();

    let mut unknown = good.clone();
    unknown["start"]["altitude"] = json!(1.0);
    let mut missing = good.clone();
    missing.as_object_mut().unwrap().remove("time_limit_s");

    for (bad, field) in [(unknown, "altitude"), (missing, "time_limit_s")] {
        let error = ScenarioFile::from_json_str(&bad.to_string()).unwrap_err();
        assert!(error.to_string().contains(field), "{error}");
    }
}

#[test]
fn stage_g_has_no_drawn_start_outside_a_scenario() {
    let car = EpisodeVariation::none(&vehicle(), realistic());

    let refused = Episode::start(&car, &scenarios(), Stage::G, FIRST_SEED);

    assert!(refused.err().unwrap().to_string().contains("MuJoCo"));
}

#[test]
fn a_bad_catalogue_is_refused_with_the_place_to_fix() {
    let cases = [
        ("ramp", "chance = 1.0", "chance = -1.0", "ramp.chance"),
        ("ramp", "enabled = true", "enable = true", "enable"),
        ("conditions.wind", "strength = [", "force = [", "wind"),
        (
            "ramp",
            "top_speed_m_s = 18.0",
            "top_speed_m_s = 0.0",
            "ramp.top_speed_m_s",
        ),
        ("halfpipe", "radius_m = [", "radius = [", "halfpipe"),
    ];
    for (table, from, to, named) in cases {
        let text = edited(DEFAULT_OBSTACLES_TOML, table, from, to);

        let error = scenarios().with_obstacles_toml(&text).unwrap_err();

        assert!(error.contains(named), "{table} {to}: {error}");
    }
}

/// 600 scenarios of one variation, drawn with only its obstacle switched on.
fn only(obstacle: &str, variation: &str) -> Vec<Scenario> {
    let catalogue = Obstacles::from_toml_str(DEFAULT_OBSTACLES_TOML).unwrap();
    let mut text = DEFAULT_OBSTACLES_TOML.to_string();
    for (id, other) in &catalogue.obstacles {
        if id != obstacle {
            text = edited(&text, id, "enabled = true", "enabled = false");
            continue;
        }
        for name in other.variations.keys().filter(|name| *name != variation) {
            let table = format!("{id}.variations.{name}");
            text = edited(&text, &table, "enabled = true", "enabled = false");
        }
    }
    many(&with_catalogue(&text), 600)
}

/// The course's obstacles, without the finish.
fn placed(scenario: &Scenario) -> &[PieceSpec] {
    let pieces = &scenario.course.pieces;
    &pieces[..pieces.len() - 1]
}

fn ground(piece: &PieceSpec) -> [f32; 2] {
    let [x, _, z] = piece.position();
    [x, z]
}

fn yaw_deg(piece: &PieceSpec) -> f32 {
    match *piece {
        PieceSpec::Ramp { yaw, .. }
        | PieceSpec::Kicker { yaw, .. }
        | PieceSpec::Halfpipe { yaw, .. }
        | PieceSpec::Finish { yaw, .. } => yaw,
        _ => panic!("no yaw read for {piece:?}"),
    }
}

/// −1 for a left kicker, 1 for a right one.
fn kicker_side(piece: &PieceSpec) -> f32 {
    match piece {
        PieceSpec::Kicker {
            side: Side::Left, ..
        } => -1.0,
        PieceSpec::Kicker {
            side: Side::Right, ..
        } => 1.0,
        _ => panic!("not a kicker: {piece:?}"),
    }
}

fn close(a: [f32; 2], b: [f32; 2]) -> bool {
    (a[0] - b[0]).abs() < 1e-3 && (a[1] - b[1]).abs() < 1e-3
}

#[test]
fn a_turned_ramp_turns_the_drivers_line_with_it() {
    let mut to_the_left = 0;
    let drawn = only("ramp", "turned");
    for scenario in &drawn {
        let line = &scenario.driver.line_m;
        let pieces = &scenario.course.pieces;
        let yaw = yaw_deg(&pieces[0]);
        assert!((3.0..=10.0).contains(&yaw.abs()), "{yaw}");
        assert!(close(ground(&pieces[0]), line[1]));
        assert_eq!(line[1][1], 0.0, "the run-up is straight");
        // Positive yaw swings +X towards −Z.
        let (sin, cos) = yaw.to_radians().sin_cos();
        for pair in line[1..].windows(2) {
            let (dx, dz) = (pair[1][0] - pair[0][0], pair[1][1] - pair[0][1]);
            let length = dx.hypot(dz);
            assert!((dx / length - cos).abs() < 1e-3 && (dz / length + sin).abs() < 1e-3);
        }
        assert!((yaw_deg(&pieces[1]) - yaw).abs() < 1e-3);
        to_the_left += usize::from(yaw > 0.0);
    }
    assert!(to_the_left > 0 && to_the_left < drawn.len());
}

#[test]
fn two_ramps_stand_on_the_line_with_the_gap_between_them() {
    for scenario in only("ramp", "two") {
        let line = &scenario.driver.line_m;
        let pieces = placed(&scenario);
        assert_eq!(pieces.len(), 2);
        assert!(close(ground(&pieces[0]), line[1]) && close(ground(&pieces[1]), line[3]));
        assert!(line.iter().all(|point| point[1] == 0.0));
        // gap_m is [60, 40]; the landing room may make it longer.
        assert!(line[3][0] - line[2][0] >= 40.0 - 1e-3, "{line:?}");
    }
}

#[test]
fn a_zigzag_moves_the_line_with_each_kicker_towards_its_side() {
    for scenario in only("kicker", "zigzag") {
        let line = &scenario.driver.line_m;
        let pieces = placed(&scenario);
        assert_eq!(pieces.len(), 3);
        for (index, piece) in pieces.iter().enumerate() {
            let (before, start) = (line[2 * index], line[2 * index + 1]);
            let shift = (start[1] - before[1]) * kicker_side(piece);
            assert!((0.5..=1.5).contains(&shift), "{shift}: {line:?}");
            assert!(close(ground(piece), start));
        }
        for pair in pieces.windows(2) {
            assert_eq!(kicker_side(&pair[0]), -kicker_side(&pair[1]));
        }
    }
}

#[test]
fn a_pair_of_kickers_stands_side_by_side() {
    for scenario in only("kicker", "pair") {
        let pieces = placed(&scenario);
        assert_eq!(pieces.len(), 2);
        assert!(close(ground(&pieces[0]), scenario.driver.line_m[1]));
        assert!(close(ground(&pieces[1]), ground(&pieces[0])));
        assert_eq!(kicker_side(&pieces[0]), -kicker_side(&pieces[1]));
    }
}

#[test]
fn an_off_centre_halfpipe_sits_off_a_straight_line() {
    for scenario in only("halfpipe", "off_centre") {
        let line = &scenario.driver.line_m;
        let [x, z] = ground(&placed(&scenario)[0]);
        assert!((x - line[1][0]).abs() < 1e-3);
        assert!((0.5..=2.0).contains(&z.abs()), "{z}");
        assert!(line.iter().all(|point| point[1] == 0.0));
    }
}

#[test]
fn the_second_of_two_shifted_halfpipes_takes_the_line_with_it() {
    for scenario in only("halfpipe", "two_shifted") {
        let line = &scenario.driver.line_m;
        let pieces = placed(&scenario);
        assert!(close(ground(&pieces[0]), line[1]) && close(ground(&pieces[1]), line[3]));
        let shift = (line[3][1] - line[2][1]).abs();
        assert!((2.0..=5.0).contains(&shift), "{shift}");
        assert!(line[3][0] - line[2][0] >= 40.0 - 1e-3, "{line:?}");
    }
}

/// A patch as the course holds it: where it starts, how far right of the line its middle
/// is, and its sizes.
struct Patch {
    start_x_m: f32,
    across_m: f32,
    length_m: f32,
    width_m: f32,
    grip: f32,
}

fn patch(piece: &PieceSpec) -> Patch {
    let PieceSpec::SlipperyPatch {
        pos,
        yaw,
        length,
        width,
        grip,
    } = *piece
    else {
        panic!("not a patch: {piece:?}");
    };
    // The driver's line of these courses runs along +X through z = 0.
    assert_eq!((pos[1], yaw), (0.0, 0.0));
    assert!((0.2..=0.5).contains(&grip), "grip {grip}");
    Patch {
        start_x_m: pos[0],
        across_m: pos[2],
        length_m: length,
        width_m: width,
        grip,
    }
}

/// The patches of a scenario whose pieces are all patches, on a straight line.
fn patches(scenario: &Scenario) -> Vec<Patch> {
    assert!(scenario.driver.line_m.iter().all(|point| point[1] == 0.0));
    placed(scenario).iter().map(patch).collect()
}

fn gap_m(first: &Patch, second: &Patch) -> f32 {
    second.start_x_m - first.start_x_m - first.length_m
}

/// A patch of the split-grip road keeps wholly to one side, its inner edge on the line.
fn side_of(patch: &Patch) -> f32 {
    assert!(
        (15.0..=30.0).contains(&patch.length_m),
        "{}",
        patch.length_m
    );
    assert!((3.0..=4.0).contains(&patch.width_m), "{}", patch.width_m);
    assert!((patch.across_m.abs() - patch.width_m / 2.0).abs() < 1e-4);
    patch.across_m.signum()
}

#[test]
fn one_slippery_patch_lies_across_the_line_and_grows_slicker_and_longer() {
    for scenario in only("slippery_patch", "one") {
        let [only] = &patches(&scenario)[..] else {
            panic!("one patch");
        };
        assert_eq!(only.across_m, 0.0);
        assert!((only.start_x_m - scenario.driver.line_m[1][0]).abs() < 1e-3);
        assert!((8.0..=20.0).contains(&only.length_m), "{}", only.length_m);
        assert!((3.0..=4.0).contains(&only.width_m), "{}", only.width_m);
        assert!((0.2..=0.5).contains(&only.grip));
    }
}

#[test]
fn several_slippery_patches_have_grip_between_them() {
    for scenario in only("slippery_patch", "several") {
        let drawn = patches(&scenario);
        assert_eq!(drawn.len(), 3);
        for pair in drawn.windows(2) {
            let gap = gap_m(&pair[0], &pair[1]);
            assert!((6.0 - 1e-3..=12.0 + 1e-3).contains(&gap), "gap {gap}");
            assert_eq!(pair[1].across_m, 0.0);
        }
    }
}

// A patch throws no car, so no landing room may push the ramp away from it.
#[test]
fn a_ramp_follows_its_slippery_patch_closely() {
    for scenario in only("slippery_patch", "before_ramp") {
        let [first, PieceSpec::Ramp { pos, .. }] = placed(&scenario) else {
            panic!("a patch, then a ramp: {:?}", scenario.course.pieces);
        };
        let first = patch(first);
        let gap = pos[0] - first.start_x_m - first.length_m;
        assert!((2.0 - 1e-3..=6.0 + 1e-3).contains(&gap), "gap {gap}");
    }
}

#[test]
fn a_split_grip_road_is_slippery_on_either_side() {
    let mut left = 0;
    let drawn = only("split_grip_road", "one_side");
    for scenario in &drawn {
        let [only] = &patches(scenario)[..] else {
            panic!("one patch");
        };
        left += usize::from(side_of(only) < 0.0);
    }
    assert!(left > 0 && left < drawn.len());
}

#[test]
fn the_slippery_side_swaps_after_a_stretch_of_grip() {
    for scenario in only("split_grip_road", "sides_swap") {
        let [first, second] = &patches(&scenario)[..] else {
            panic!("two patches");
        };
        assert_eq!(side_of(first), -side_of(second));
        let gap = gap_m(first, second);
        assert!((4.0 - 1e-3..=8.0 + 1e-3).contains(&gap), "gap {gap}");
    }
}

#[test]
fn a_slippery_middle_holds_the_whole_car_with_little_to_spare() {
    for scenario in only("split_grip_road", "slippery_middle") {
        let [only] = &patches(&scenario)[..] else {
            panic!("one patch");
        };
        assert_eq!(only.across_m, 0.0);
        // The tyres are 1.96 m out to out.
        assert!((2.0..=2.4).contains(&only.width_m), "{}", only.width_m);
    }
}

// The planner's limit holds for one plate and a finish only.
#[test]
fn the_limit_says_nothing_of_a_slippery_scenario() {
    for obstacle in ["slippery_patch", "split_grip_road"] {
        let catalogue = Obstacles::from_toml_str(DEFAULT_OBSTACLES_TOML).unwrap();
        for variation in catalogue.obstacles[obstacle].variations.keys() {
            for scenario in only(obstacle, variation).iter().take(20) {
                let verdict = judge_scenario(scenario, &vehicle(), realistic());
                assert_eq!(verdict, ScenarioVerdict::Unknown, "{obstacle}/{variation}");
            }
        }
    }
}

#[test]
fn a_bad_shove_is_refused_by_name() {
    let file = file_of(generate(&scenarios(), FIRST_SEED));
    let mut good: Value = serde_json::from_str(&file.to_json().unwrap()).unwrap();
    good["shoves"] = json!([{
        "trigger": { "at_step": 0 },
        "point_m": [2.0, 0.0, 0.0],
        "impulse_n_s": [0.0, 0.0, 100.0],
        "angular_limit_n_m_s": 0.0
    }]);
    ScenarioFile::from_json_str(&good.to_string()).unwrap();
    // 1e39 is more than an f32 holds.
    let cases = [
        ("/shoves/0/point_m", json!([1e39, 0.0, 0.0]), "point_m"),
        ("/shoves/0/point_m", json!([0.0, 0.0]), "point_m"),
        (
            "/shoves/0/impulse_n_s",
            json!([0.0, 1e39, 0.0]),
            "impulse_n_s",
        ),
        (
            "/shoves/0/angular_limit_n_m_s",
            json!(-1.0),
            "angular_limit_n_m_s",
        ),
        (
            "/shoves/0/angular_limit_n_m_s",
            json!(1e39),
            "angular_limit_n_m_s",
        ),
    ];
    for (pointer, value, field) in cases {
        let mut bad = good.clone();
        *bad.pointer_mut(pointer).unwrap() = value;

        let error = ScenarioFile::from_json_str(&bad.to_string()).unwrap_err();

        let message = error.to_string();
        assert!(message.contains(field), "{pointer}: {message}");
    }
    let mut unknown = good.clone();
    unknown["shoves"][0]["angular_n_m_s"] = json!([0.0, 0.0, 0.0]);
    let mut missing = good.clone();
    missing["shoves"][0]
        .as_object_mut()
        .unwrap()
        .remove("point_m");

    for (bad, field) in [(unknown, "angular_n_m_s"), (missing, "point_m")] {
        let error = ScenarioFile::from_json_str(&bad.to_string()).unwrap_err();
        assert!(error.to_string().contains(field), "{error}");
    }
}

// The reported car weighs 1,700 kg without gas and 100 kg of gas sits 0.3 m behind the
// frame's origin, so the centre of mass is 0.3 × 100 / 1800 m behind the dry one. A push
// 2 m ahead of the origin twists far past 100 N·m·s and is shrunk to it.
#[test]
fn a_reloaded_shove_pushes_as_the_unsaved_one_about_the_centre_of_mass_with_its_gas() {
    const VEHICLE: &str = include_str!("../../../configs/vehicle_reported.toml");
    const MODES: &str = concat!(
        include_str!("../../../configs/modes_reported.toml"),
        "\n",
        include_str!("../../../configs/pressure_air.toml")
    );
    let vehicle = VehicleConfig::from_toml_str(VEHICLE).unwrap();
    let mode = ModesConfig::from_toml_str(MODES).unwrap().realistic;
    let config = scenarios();
    let mut scenario =
        generate_scenario(&EpisodeVariation::none(&vehicle, mode), &config, FIRST_SEED).unwrap();
    scenario.start.air_kg = 100.0;
    let limit_n_m_s = 100.0;
    scenario.shoves = vec![Shove {
        trigger: Trigger::AtStep(0),
        point_m: Vector::new(2.0, 0.0, 0.0),
        impulse_n_s: Vector::new(0.0, 0.0, 5000.0),
        angular_limit_n_m_s: limit_n_m_s,
    }];
    let mut file = file_of(scenario);
    file.car = "reported".to_string();
    let read = ScenarioFile::from_json_str(&file.to_json().unwrap()).unwrap();
    let push = |scenario: &Scenario| {
        Episode::from_scenario(&vehicle, mode, &config, scenario)
            .unwrap()
            .begin_external_step([0.0; NOZZLE_COUNT])
            .unwrap()
            .push
    };

    let unsaved = push(&file.scenario);
    let reloaded = push(&read.scenario);

    assert_eq!(read, file);
    assert_eq!(reloaded, unsaved);
    let dry_m = file.scenario.car_values.center_of_mass_m[0];
    let mass_kg = file.scenario.car_values.mass_kg;
    let with_gas_m = dry_m + (-0.3 - dry_m) * 100.0 / (mass_kg + 100.0);
    let size = |v: [f32; 3]| v.iter().map(|x| x * x).sum::<f32>().sqrt();
    assert!((size(unsaved.angular_n_m_s) - limit_n_m_s).abs() < 1e-2);
    let expected_n_s = limit_n_m_s / (2.0 - with_gas_m);
    let found_n_s = size(unsaved.impulse_n_s);
    assert!((found_n_s - expected_n_s).abs() < 1e-3, "{found_n_s}");
    // About the dry centre the same limit would leave more of the push.
    assert!(limit_n_m_s / (2.0 - dry_m) - found_n_s > 0.1);
}

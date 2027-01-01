//! The stage G generator and its saved file: what appears, what difficulty changes, that
//! the random streams are independent, which seeds are refused and which fields.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

mod common;

use std::collections::BTreeSet;

use common::{realistic, scenarios, vehicle};
use nl_sim::course::PieceSpec;
use nl_sim::episode::Episode;
use nl_sim::obstacles::{DEFAULT_OBSTACLES_TOML, Obstacles};
use nl_sim::randomization::EpisodeVariation;
use nl_sim::scenario::{
    Scenario, ScenarioFile, TRAINING_SEEDS, VALIDATION_SEEDS, check_scenario_seed, training_seed,
};
use nl_sim::scenario_gen::generate_scenario;
use nl_sim::scenarios::{ScenariosConfig, Stage};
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
    assert_eq!(catalogue.obstacles.len(), 6);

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
    let off = edited(
        DEFAULT_OBSTACLES_TOML,
        "ramp",
        "enabled = true",
        "enabled = false",
    );
    let changed = with_catalogue(&off);

    for before in many(&scenarios(), 400) {
        let after = generate(&changed, before.seed);
        assert_ne!(after.obstacle, "ramp");
        if before.obstacle != "ramp" {
            assert_eq!(unsigned(after), unsigned(before));
        }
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
fn no_scenario_is_faster_than_its_obstacles_provisional_top_speed() {
    let catalogue = Obstacles::from_toml_str(DEFAULT_OBSTACLES_TOML).unwrap();
    assert!(
        catalogue
            .obstacles
            .values()
            .all(|o| o.top_speed_provisional)
    );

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
fn a_bad_field_is_refused_by_name() {
    let file = file_of(generate(&scenarios(), FIRST_SEED));
    let good: Value = serde_json::from_str(&file.to_json().unwrap()).unwrap();
    let cases: [(&str, Value, &str); 14] = [
        ("/version", json!(2), "version"),
        ("/units/length", json!("ft"), "units"),
        ("/seed", json!(30_000_000), "seed"),
        ("/car", json!(3), "car"),
        ("/start/position_m", json!([0.0, 1.0]), "start.position_m"),
        (
            "/start/rotation_xyzw",
            json!([1.0, 1.0, 0.0, 0.0]),
            "start.rotation_xyzw",
        ),
        ("/start/air_kg", json!(-1.0), "start.air_kg"),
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
            "top_speed_m_s = 25.0",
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

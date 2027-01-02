//! The shapes the hard hits throw the car at are the generator's own, at the ends of the
//! catalogue's ranges, and each top speed in configs/obstacles.toml is the one both cars
//! measured on them (docs/research/hard-hits.md).

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

#[path = "../examples/obstacle_throws/throws.rs"]
mod throws;

use std::collections::{BTreeMap, BTreeSet};

use nl_rules::obstacles::Obstacles;
use nl_rules::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig};
use serde_json::Value;
use throws::{Export, Throw, export, to_toml};

/// cpp/tests/test_hard_hits.cpp compares this file with its own hand-built ramp.
const RAMP_FIXTURE: &str = "cpp/tests/data/ramp_shapes.toml";
const CARS: [&str; 2] = ["current", "reported"];
/// The speeds the hits are thrown at, as the course pieces' are.
const SPEEDS_M_S: [f64; 8] = [5.0, 10.0, 15.0, 18.0, 20.0, 25.0, 30.0, 35.0];
/// Attitudes of each shape.
const ATTITUDES: usize = 3;

/// Read when the test runs: the crate is not built from these files.
fn read(path: &str) -> String {
    let file = format!("{}/../../{path}", env!("CARGO_MANIFEST_DIR"));
    std::fs::read_to_string(&file).unwrap_or_else(|error| panic!("{file}: {error}"))
}

fn of<'a>(export: &'a Export, obstacle: &str, variation: &str) -> Vec<&'a Throw> {
    export
        .throws
        .iter()
        .filter(|throw| throw.obstacle == obstacle && throw.variation == variation)
        .collect()
}

fn sides(throws: &[&Throw]) -> BTreeSet<i8> {
    throws.iter().map(|throw| throw.side).collect()
}

#[test]
fn the_cpp_fixture_is_the_exporters_ramp() {
    let ramp = of(&export().unwrap(), "ramp", "straight")
        .into_iter()
        .find(|throw| {
            throw
                .name
                .starts_with("1:angle_deg=8 1:radius_m=110 1:width_m=10")
        })
        .cloned()
        .unwrap();

    let alone = Export {
        variations: vec![("ramp".to_string(), "straight".to_string())],
        throws: vec![ramp],
    };

    assert_eq!(to_toml(&alone), read(RAMP_FIXTURE));
}

#[test]
fn every_end_of_every_range_and_both_sides_are_thrown_at() {
    let export = export().unwrap();

    // Radius, width and angle.
    assert_eq!(of(&export, "ramp", "straight").len(), 8);
    // And the turn's two ends, to either side.
    assert_eq!(of(&export, "ramp", "turned").len(), 32);
    // The second ramp is the first again, further on.
    assert_eq!(of(&export, "ramp", "two").len(), 8);
    // The two kickers' sizes apart, thrown at from either side.
    assert_eq!(of(&export, "kicker", "pair").len(), 128);
    for (obstacle, variation) in [
        ("kicker", "one_side"),
        ("kicker", "zigzag"),
        ("kicker", "pair"),
        ("halfpipe", "centred"),
        ("halfpipe", "off_centre"),
        ("halfpipe", "two_shifted"),
    ] {
        let thrown = of(&export, obstacle, variation);
        assert_eq!(
            sides(&thrown),
            BTreeSet::from([-1, 1]),
            "{obstacle}/{variation}"
        );
    }
}

#[test]
fn plates_and_patches_are_listed_with_no_shape() {
    let export = export().unwrap();

    for (obstacle, variation) in &export.variations {
        let flat = obstacle.ends_with("_plate")
            || obstacle == "split_grip_road"
            || (obstacle == "slippery_patch" && variation != "before_ramp");
        assert_eq!(
            of(&export, obstacle, variation).is_empty(),
            flat,
            "{obstacle}/{variation}"
        );
    }
    assert_eq!(export.variations.len(), 27);
}

#[test]
fn the_ramp_past_a_patch_is_thrown_at_as_any_ramp_is() {
    let export = export().unwrap();

    // Radius, width and angle: the patch's length and grip are not the ramp's.
    assert_eq!(of(&export, "slippery_patch", "before_ramp").len(), 8);
}

#[test]
fn each_shape_starts_at_the_origin_and_no_normal_leans_forward() {
    for throw in &export().unwrap().throws {
        let name = format!("{}/{} {}", throw.obstacle, throw.variation, throw.name);
        let nearest_m = throw
            .hulls
            .iter()
            .flatten()
            .map(|point| point[0].hypot(point[2]))
            .fold(f64::INFINITY, f64::min);
        // The widest piece's corner is 8 m to the side of its start.
        assert!(nearest_m <= 8.0 + 1e-3, "{name}: {nearest_m}");
        assert!(
            throw.normals.iter().all(|normal| normal[0] <= 1e-6),
            "{name}"
        );
    }
}

#[test]
fn a_table_tops_last_climb_is_the_rise_after_its_flat_top() {
    let export = export().unwrap();

    for throw in &export.throws {
        let two_levels =
            (throw.obstacle.as_str(), throw.variation.as_str()) == ("table_top", "two_levels");
        assert_eq!(
            throw.last_climb_m > 0.0,
            two_levels,
            "{}: {}",
            throw.variation,
            throw.last_climb_m
        );
    }
    // A 0.8 m way up (radius 110 m) is 110 × √(2 × 0.8 / 110) m, then the 8 m top.
    let first = of(&export, "table_top", "two_levels")
        .iter()
        .map(|throw| throw.last_climb_m)
        .fold(f64::INFINITY, f64::min);
    assert!((first - (110.0 * (1.6_f64 / 110.0).sqrt() + 8.0)).abs() < 1e-3);
}

/// What one car measured of a variation.
#[derive(Debug, Clone, Copy, PartialEq)]
enum Measured {
    NoSolids,
    /// None if a hit failed at the slowest speed.
    TopSpeed(Option<f64>),
}

/// Works the top speed out again from every hit: the last speed before the first at which
/// any hit failed.
fn measured(variation: &Value, shapes: usize) -> Measured {
    if variation["solids"] == false {
        assert_eq!(shapes, 0, "{variation}");
        return Measured::NoSolids;
    }
    let hits = variation["hits"].as_array().unwrap();
    assert_eq!(hits.len(), shapes * ATTITUDES * SPEEDS_M_S.len());
    let passes_at = |speed_m_s: f64| {
        let mut at_speed = hits
            .iter()
            .filter(|hit| hit["speed_m_s"].as_f64() == Some(speed_m_s))
            .peekable();
        assert!(at_speed.peek().is_some(), "no hit at {speed_m_s} m/s");
        at_speed.all(|hit| hit["pass"] == true)
    };
    let top = SPEEDS_M_S.into_iter().take_while(|s| passes_at(*s)).last();
    assert_eq!(variation["top_speed_m_s"].as_f64(), top);
    Measured::TopSpeed(top)
}

/// Every variation's measurement by one car, checked to be of today's shapes.
fn measurements(car: &str, text: &str, export: &Export) -> BTreeMap<(String, String), Measured> {
    let file: Value = serde_json::from_str(text).unwrap();
    let shapes: toml::Table = to_toml(export).parse().unwrap();
    assert_eq!(file["car"], car);
    assert_eq!(file["complete"], true, "{car}: the run stopped part way");
    assert_eq!(
        file["shapes_hash"].as_str(),
        shapes["shapes_hash"].as_str(),
        "{car}: the shapes have changed since the hits: run hard_hits --shapes again"
    );
    file["variations"]
        .as_array()
        .unwrap()
        .iter()
        .map(|variation| {
            let name = |key: &str| variation[key].as_str().unwrap().to_string();
            let (obstacle, name) = (name("obstacle"), name("variation"));
            let count = of(export, &obstacle, &name).len();
            ((obstacle, name), measured(variation, count))
        })
        .collect()
}

#[test]
fn each_top_speed_is_the_lower_of_what_both_cars_measured() {
    let catalogue = Obstacles::built_in().unwrap();
    let export = export().unwrap();
    let cars = CARS.map(|car| {
        let results = read(&format!("results/obstacle_hits_{car}.json"));
        measurements(car, &results, &export)
    });
    let plate_speed_m_s = ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML)
        .unwrap()
        .stage_f
        .speed_m_s[1];
    assert!(cars.iter().all(|car| car.len() == export.variations.len()));

    for (id, obstacle) in &catalogue.obstacles {
        assert!(!obstacle.top_speed_provisional, "{id}");
        let mut tops = Vec::new();
        let mut flat = 0;
        for (name, variation) in &obstacle.variations {
            let key = (id.clone(), name.clone());
            match (cars[0][&key], cars[1][&key]) {
                (Measured::NoSolids, Measured::NoSolids) => flat += 1,
                (Measured::TopSpeed(current), Measured::TopSpeed(reported)) => {
                    let lower = current.zip(reported).map(|(a, b)| a.min(b));
                    assert_eq!(
                        variation.enabled,
                        lower.is_some(),
                        "{id}/{name}: on exactly when a speed passed"
                    );
                    tops.extend(lower);
                }
                other => panic!("{id}/{name}: the cars disagree on its shape: {other:?}"),
            }
        }
        let expected = if flat == obstacle.variations.len() {
            f64::from(plate_speed_m_s)
        } else {
            // With every variation off, the slowest speed tested.
            tops.into_iter().reduce(f64::min).unwrap_or(SPEEDS_M_S[0])
        };
        assert_eq!(f64::from(obstacle.top_speed_m_s), expected, "{id}");
    }
}

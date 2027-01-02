//! The shapes the hard hits throw the car at are the generator's own, at the ends of the
//! catalogue's ranges (docs/research/hard-hits.md).

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

#[path = "../examples/obstacle_throws/throws.rs"]
mod throws;

use std::collections::BTreeSet;

use throws::{Export, Throw, export, to_toml};

/// cpp/tests/test_hard_hits.cpp compares this file with its own hand-built ramp.
const RAMP_FIXTURE: &str = include_str!("../../../cpp/tests/data/ramp_shapes.toml");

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

    assert_eq!(to_toml(&alone), RAMP_FIXTURE);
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
fn plates_are_listed_with_no_shape() {
    let export = export().unwrap();

    for (obstacle, variation) in &export.variations {
        let plate = obstacle.ends_with("_plate");
        assert_eq!(
            of(&export, obstacle, variation).is_empty(),
            plate,
            "{obstacle}/{variation}"
        );
    }
    assert_eq!(export.variations.len(), 21);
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

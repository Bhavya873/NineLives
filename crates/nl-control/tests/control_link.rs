//! The control link against `docs/control-link.md` and the committed example messages.
//!
//! A change to what a byte means must fail here until `VERSION` is raised. The new
//! version's examples are then written once with
//! `WRITE_CONTROL_LINK_EXAMPLES=1 cargo test -p nl-control --test control_link committed`,
//! which never overwrites a file.

#![allow(clippy::unwrap_used)]

#[path = "control_link/document.rs"]
mod document;
#[path = "control_link/examples.rs"]
mod examples;

use std::io::Write as _;
use std::path::PathBuf;

use examples::{command, state_bare, state_full};
use nl_control::link::{
    COMMAND_BYTES, CommandMessage, LinkError, STATE_BYTES, StateMessage, VERSION,
};
use nl_rules::conventions::NOZZLE_NAMES;
use nl_rules::forecast::EDGE_FAR_M;
use nl_rules::hash::{FNV_OFFSET_BASIS, fnv1a_add_bytes};
use nl_rules::input::{
    BUTTON_BOOST, BUTTON_CHAOS, BUTTON_HOP, BUTTON_RESET, FIRST_MANUAL_NOZZLE_BIT,
};
use nl_rules::obs::{OBS_SPEC, obs_schema_hash};
use nl_rules::pressure_air::{CURVE_CAPACITY, CurvePoint, PressureCurve};

fn example_path(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join(format!("tests/control_link/v{VERSION}/{name}.bin"))
}

fn committed(name: &str) -> Vec<u8> {
    let path = example_path(name);
    std::fs::read(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

/// Each example's name and what this build encodes it to.
fn encoded_examples() -> [(&'static str, Vec<u8>); 3] {
    [
        ("state_full", state_full().encode().unwrap()),
        ("state_bare", state_bare().encode().unwrap()),
        ("command", command().encode().unwrap()),
    ]
}

/// Decodes `bytes` as the kind of message the example `name` is.
fn decode_as(name: &str, bytes: &[u8]) -> Result<(), LinkError> {
    if name == "command" {
        CommandMessage::decode(bytes).map(drop)
    } else {
        StateMessage::decode(bytes).map(drop)
    }
}

/// `bytes` with `new` written at `offset` and a checksum that matches again.
fn resealed(mut bytes: Vec<u8>, offset: usize, new: &[u8]) -> Vec<u8> {
    bytes[offset..offset + new.len()].copy_from_slice(new);
    let end = bytes.len() - 8;
    let checksum = fnv1a_add_bytes(FNV_OFFSET_BASIS, &bytes[..end]);
    bytes[end..].copy_from_slice(&checksum.to_le_bytes());
    bytes
}

/// Where the document puts the value called `name`.
fn offset_of(name: &str) -> usize {
    let rows = document::rows();
    let row = rows.iter().find(|row| row.name == name);
    row.unwrap_or_else(|| panic!("the document has no {name}"))
        .offset
}

#[test]
fn the_examples_encode_to_the_committed_bytes() {
    for (name, bytes) in encoded_examples() {
        if std::env::var_os("WRITE_CONTROL_LINK_EXAMPLES").is_some() {
            std::fs::create_dir_all(example_path(name).parent().unwrap()).unwrap();
            std::fs::File::create_new(example_path(name))
                .expect("an example of this version exists and is never overwritten")
                .write_all(&bytes)
                .unwrap();
        }

        assert!(
            bytes == committed(name),
            "{name} no longer encodes to its committed bytes: a layout change needs a new VERSION"
        );
    }
}

#[test]
fn the_committed_bytes_decode_to_the_examples() {
    let full = StateMessage::decode(&committed("state_full")).unwrap();
    let bare = StateMessage::decode(&committed("state_bare")).unwrap();
    let answer = CommandMessage::decode(&committed("command")).unwrap();

    assert_eq!(full, state_full());
    assert_eq!(bare, state_bare());
    assert_eq!(answer, command());
}

#[test]
fn the_documents_values_stand_at_its_offsets_and_cover_every_byte() {
    let rows = document::rows();

    for (example, length) in [
        ("state_full", STATE_BYTES),
        ("state_bare", STATE_BYTES),
        ("command", COMMAND_BYTES),
    ] {
        let bytes = committed(example);
        let mut end = 0;
        for row in &rows {
            let Some(expected) = row.bytes_of(example) else {
                continue;
            };
            assert_eq!(row.offset, end, "{example}: gap or overlap at {}", row.name);
            end += expected.len();
            assert_eq!(bytes[row.offset..end], expected, "{example}: {}", row.name);
        }
        assert_eq!(end, bytes.len(), "{example}: the document stops early");
        assert_eq!(end, length, "{example}");
    }
}

#[test]
fn the_document_names_every_observation_with_its_range() {
    let rows = document::rows();

    let documented: Vec<(String, &str)> = rows
        .iter()
        .filter_map(|row| {
            let name = row.name.strip_prefix("observation.")?;
            Some((name.to_string(), row.cell("range").unwrap()))
        })
        .collect();
    let expected: Vec<(String, String)> = OBS_SPEC
        .iter()
        .map(|field| {
            (
                field.name.to_string(),
                format!("{} to {}", field.low, field.high),
            )
        })
        .collect();

    assert_eq!(documented.len(), expected.len());
    for ((name, range), (expected_name, expected_range)) in documented.iter().zip(&expected) {
        assert_eq!((name, *range), (expected_name, expected_range.as_str()));
    }
    assert!(document::text().contains(&obs_schema_hash()));
}

#[test]
fn the_document_lists_every_button_bit() {
    let manual = NOZZLE_NAMES.iter().enumerate().map(|(index, nozzle)| {
        let bit = FIRST_MANUAL_NOZZLE_BIT as usize + index;
        format!("| {bit} | Manual nozzle {nozzle} |")
    });

    for row in manual {
        assert!(document::text().contains(&row), "missing {row}");
    }
    for (button, label) in [
        (BUTTON_HOP, "Hop"),
        (BUTTON_BOOST, "Boost"),
        (BUTTON_CHAOS, "Chaos"),
        (BUTTON_RESET, "Reset"),
    ] {
        let start = format!("| {} | {label}", button.trailing_zeros());
        assert!(document::text().contains(&start), "missing {start}");
    }
}

#[test]
fn the_document_marks_the_sensor_section_as_reserved() {
    let rows = document::rows();

    let sensors = rows
        .iter()
        .find(|row| row.name == "sensors.byte_count")
        .unwrap();

    assert_eq!(sensors.section, "Reserved for sensor readings");
}

// These change what a message means without moving a byte, so the examples cannot see it.
#[test]
fn what_version_1_means_beyond_its_layout_is_unchanged() {
    assert_eq!(
        VERSION, 1,
        "a new version pins its own meanings and examples"
    );
    assert_eq!(obs_schema_hash(), "9cfb7c4a8a03a228");
    assert_eq!(
        NOZZLE_NAMES,
        [
            "L_FL", "L_FR", "L_RL", "L_RR", "S_FL", "S_RL", "S_FR", "S_RR", "B_L", "B_R"
        ]
    );
    assert_eq!(
        [BUTTON_HOP, BUTTON_BOOST, BUTTON_CHAOS, BUTTON_RESET],
        [1, 2, 4, 8]
    );
    assert_eq!(FIRST_MANUAL_NOZZLE_BIT, 4);
    assert_eq!(EDGE_FAR_M, 6.0);
}

#[test]
fn a_changed_body_byte_is_refused_by_the_checksum() {
    let mut bytes = committed("state_full");
    bytes[offset_of("state.height_m")] ^= 1;

    let error = StateMessage::decode(&bytes).unwrap_err();

    assert!(
        matches!(error, LinkError::BadChecksum { stated, computed } if stated != computed),
        "{error}"
    );
    assert!(error.to_string().contains("broken checksum"), "{error}");
}

#[test]
fn no_single_changed_byte_of_an_example_is_accepted() {
    for (name, bytes) in encoded_examples() {
        for index in 0..bytes.len() {
            let mut broken = bytes.clone();
            broken[index] ^= 1;

            assert!(decode_as(name, &broken).is_err(), "{name}: byte {index}");
        }
    }
}

#[test]
fn an_unknown_version_is_refused_and_both_versions_are_named() {
    for (name, bytes) in encoded_examples() {
        let newer = resealed(bytes, offset_of("version"), &2u16.to_le_bytes());
        let mut longer = newer.clone();
        longer.extend_from_slice(&[0; 16]);

        for message in [newer, longer] {
            let error = decode_as(name, &message).unwrap_err();

            assert_eq!(
                error.to_string(),
                "unknown control link version 2: this build reads version 1",
                "{name}"
            );
        }
    }
}

#[test]
fn a_message_of_the_wrong_length_is_refused() {
    for (name, bytes) in encoded_examples() {
        let mut longer = bytes.clone();
        longer.push(0);
        for length in [0, 3, 7, 8, bytes.len() - 1, bytes.len() + 1] {
            let found = &longer[..length];

            let error = decode_as(name, found).unwrap_err();

            // Too short even for the first four letters reads as cut short too.
            assert_eq!(
                error,
                LinkError::WrongLength {
                    found: length,
                    expected: bytes.len()
                },
                "{name}"
            );
        }
    }
}

#[test]
fn a_message_that_is_not_one_of_ours_is_refused() {
    let bytes = resealed(committed("command"), 0, b"MCAP");

    assert_eq!(
        CommandMessage::decode(&bytes),
        Err(LinkError::NotALinkMessage)
    );
}

#[test]
fn a_command_is_not_read_as_a_state_nor_a_state_as_a_command() {
    assert_eq!(
        StateMessage::decode(&committed("command")),
        Err(LinkError::WrongKind {
            found: 2,
            expected: 1
        })
    );
    assert_eq!(
        CommandMessage::decode(&committed("state_full")),
        Err(LinkError::WrongKind {
            found: 1,
            expected: 2
        })
    );
}

#[test]
fn a_state_with_a_bad_value_is_refused_by_name() {
    const CURVE_ROWS: &str = "actuators.mode.pressure_air.curve_rows";
    for (example, name, new, named) in [
        (
            "state_full",
            "state.wheel_contact",
            2,
            "state.wheel_contact",
        ),
        ("state_full", "has_actuators", 2, "has_actuators"),
        (
            "state_full",
            "actuators.hop_boost.boost_active",
            2,
            "boost_active",
        ),
        (
            "state_full",
            "actuators.mode.unlimited_air",
            2,
            "unlimited_air",
        ),
        (
            "state_full",
            "actuators.mode.refill_min_wheels",
            5,
            "refill_min_wheels",
        ),
        ("state_full", "actuators.boost_held", 2, "boost_held"),
        ("state_full", "actuators.wheels_down", 5, "wheels_down"),
        (
            "state_full",
            "actuators.thrusters_locked",
            2,
            "thrusters_locked",
        ),
        (
            "state_full",
            "actuators.has_pressure_air",
            2,
            "has_pressure_air",
        ),
        ("state_full", CURVE_ROWS, 1, "curve_rows is 1"),
        ("state_full", CURVE_ROWS, 49, "curve_rows is 49"),
        ("state_full", "has_landing", 2, "has_landing"),
        ("state_full", "landing.on_obstacle", 2, "on_obstacle"),
        ("state_full", "landing.limited_air", 2, "limited_air"),
        ("state_full", "sensors.byte_count", 1, "sensors.byte_count"),
        // Bytes that are not in use: a missing part, and the curve's fourth row.
        ("state_bare", "actuators.tank.air_kg", 1, "has_actuators"),
        ("state_bare", "landing.air_kg", 1, "has_landing"),
        ("state_full", CURVE_ROWS, 2, "curve"),
    ] {
        let bytes = resealed(committed(example), offset_of(name), &[new]);

        let error = StateMessage::decode(&bytes).unwrap_err().to_string();

        assert!(error.contains(named), "{example} {name} = {new}: {error}");
    }
}

#[test]
fn a_throttle_outside_0_to_1_is_neither_written_nor_read() {
    for bad in [-0.5, 1.5, f32::NAN, f32::INFINITY] {
        let mut message = command();
        message.throttles[9] = bad;
        let received = resealed(
            committed("command"),
            offset_of("throttles") + 9 * 4,
            &bad.to_le_bytes(),
        );

        for error in [
            message.encode().unwrap_err(),
            CommandMessage::decode(&received).unwrap_err(),
        ] {
            assert!(
                matches!(error, LinkError::BadThrottle { nozzle: "B_R", .. }),
                "{bad}: {error}"
            );
        }
    }
}

#[test]
fn a_state_the_reader_would_refuse_is_not_written() {
    let mut too_many_down = state_full();
    let mut too_many_to_refill = state_full();
    if let Some(actuators) = &mut too_many_down.ctx.actuators {
        actuators.wheels_down = 5;
    }
    if let Some(actuators) = &mut too_many_to_refill.ctx.actuators {
        // 260 would read as 4 if it were cut to one byte.
        actuators.mode.refill_min_wheels = 260;
    }

    for (message, named) in [
        (too_many_down, "wheels_down is 5"),
        (too_many_to_refill, "refill_min_wheels is 260"),
    ] {
        let error = message.encode().unwrap_err().to_string();

        assert!(error.contains(named), "{error}");
    }
}

#[test]
fn the_shortest_and_longest_curves_come_back_whole() {
    for rows in [2, CURVE_CAPACITY] {
        let points: Vec<CurvePoint> = (1..=rows)
            .map(|row| CurvePoint {
                density_kg_m3: row as f32,
                pressure_pa: 1000.0 * row as f32,
                temperature_k: 70.0 + row as f32,
            })
            .collect();
        let mut sent = state_full();
        if let Some(air) = sent
            .ctx
            .actuators
            .as_mut()
            .and_then(|actuators| actuators.mode.pressure_air.as_mut())
        {
            air.curve = PressureCurve::new(&points).unwrap();
        }

        let received = StateMessage::decode(&sent.encode().unwrap()).unwrap();

        assert_eq!(received, sent, "{rows} rows");
    }
}

#[test]
fn a_mode_without_pressure_air_and_a_landing_never_reached_come_back_whole() {
    let mut sent = state_full();
    if let Some(actuators) = &mut sent.ctx.actuators {
        actuators.mode.pressure_air = None;
    }
    if let Some(landing) = &mut sent.ctx.landing {
        landing.time_s = f32::INFINITY;
        landing.gap_m = f32::INFINITY;
    }

    let received = StateMessage::decode(&sent.encode().unwrap()).unwrap();

    assert_eq!(received, sent);
}

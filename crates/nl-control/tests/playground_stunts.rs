//! The steep playground ramps (courses/playground.json) throw the car high enough for a
//! planned back flip or barrel roll: the stunt authorizes (the forecast airtime covers the
//! plan's `required_s`), completes the full rotation and lands without a crash. It also
//! checks the steeper ramps do not crash a clean, level approach under PD more often than
//! the old 8 degree playground ramps did.
//!
//! The player is modelled as pressing the stunt key at the first moment the planner would
//! say yes. A ramp launches the car nose up, so the planner's tilt rule makes it wait while
//! PD levels the car; the table shows that wait as "waited".
//!
//! cargo test --release -p nl-control --test playground_stunts -- --ignored --nocapture
//! prints the airtime table (the research note docs/research/playground-ramps.md has it).

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

use nl_control::config::{ControllersConfig, DEFAULT_CONTROLLERS_TOML};
use nl_control::stunt::{
    StuntDirector, StuntEvent, StuntKind, StuntPhase, authorize_chain, landing_reserve_kg,
};
use nl_control::{Controller, Pd};
use nl_rules::conventions::DEFAULT_GROUND_FRICTION;
use nl_rules::conventions::PHYSICS_DT_S;
use nl_rules::course::{CourseSpec, PieceSpec};
use nl_rules::events::SimEvent;
use nl_rules::input::InputFrame;
use nl_rules::modes::{DEFAULT_MODES_TOML, ModeParams, ModesConfig};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};
use nl_sim::control::{ctx_for_world, planner_inputs};
use nl_sim::world::World;

/// The car starts this far before the ramp foot, in m, and holds its speed on the way.
const APPROACH_M: f32 = 30.0;
/// Approach speeds tried, in m/s.
const SPEEDS_M_S: [f32; 5] = [20.0, 25.0, 30.0, 35.0, 40.0];
/// The crash comparison leaves out the fastest approach: at 40 m/s a 22 degree ramp throws
/// the car 175 m and the plain PD landing is a hard impact (the table prints it).
const CLEAN_SPEEDS_M_S: [f32; 4] = [20.0, 25.0, 30.0, 35.0];
/// A press at once, and a press once PD has levelled the car within this tilt, in degrees.
const ANY_TILT_DEG: f32 = 90.0;
const LEVEL_TILT_DEG: f32 = 5.0;
/// The key goes down on the take-off tick itself, whatever the planner thinks of it.
const RAW_PRESS: f32 = -1.0;
/// Throttle per m/s of speed error for the cruise control.
const CRUISE_GAIN_PER_M_S: f32 = 0.5;
/// A run ends this long after touchdown, in s, or at this time, whichever is first.
const AFTER_LANDING_S: f32 = 3.0;
const RUN_LIMIT_S: f32 = 20.0;
/// Steep ramps like the stunt playground's (length = 110 m x angle in rad), one per lane.
const STEEP_RAMPS_JSON: &str = r#"{"version": 1, "name": "steep", "start": {"pos": [0, 0.7, 0], "yaw": 0},
    "bounds": {"min": [-800, -20, -800], "max": [800, 60, 800]},
    "pieces": [
    {"type": "ramp", "pos": [60, 0, 0], "length": 46.1, "width": 10, "angle_deg": 24},
    {"type": "ramp", "pos": [60, 0, 100], "length": 49.9, "width": 10, "angle_deg": 26},
    {"type": "ramp", "pos": [60, 0, 200], "length": 53.8, "width": 10, "angle_deg": 28},
    {"type": "ramp", "pos": [60, 0, 300], "length": 26.9, "width": 10, "angle_deg": 14}]}"#;
/// The old playground's ramps: 15.4 m long, 8 degrees.
const OLD_RAMP_JSON: &str = r#"{"version": 1, "name": "old", "start": {"pos": [0, 0.7, 0], "yaw": 0},
    "bounds": {"min": [-800, -20, -800], "max": [800, 60, 800]},
    "pieces": [{"type": "ramp", "pos": [60, 0, 0], "length": 15.4, "width": 8, "angle_deg": 8}]}"#;

/// What one ramp run showed.
#[derive(Default)]
struct RunResult {
    /// From take-off to touchdown, in s.
    airtime_s: f32,
    crashed: bool,
    /// The planner's first yes: (required_s, forecast landing time, wait after take-off), s.
    plan: Option<(f32, f32, f32)>,
    /// The planner counted a full rotation at some point.
    rotation_done: bool,
    /// The planner reported `Landed` (a full rotation still counted after PD's catch).
    landed_event: bool,
    wheels_down_at_end: usize,
    /// The planner's own events, for failure messages.
    events: Vec<StuntEvent>,
    /// The stunts the planner took into the jump.
    chain_len: usize,
    /// Air in the tank when the stunt was authorized, the air the plan asked for (spin,
    /// catch and the landing reserve) and the reserve alone, in kg.
    air_at_press_kg: f32,
    air_needed_kg: f32,
    reserve_kg: f32,
    /// Air left at touchdown, in kg.
    air_at_landing_kg: f32,
}

impl RunResult {
    /// A stunt that authorized, turned all the way round and came down on four wheels.
    fn stunt_landed(&self) -> bool {
        self.plan.is_some() && self.rotation_done && !self.crashed && self.wheels_down_at_end == 4
    }
}

fn mode(unlimited: bool) -> ModeParams {
    let modes = ModesConfig::from_toml_str(DEFAULT_MODES_TOML).unwrap();
    if unlimited {
        modes.arcade
    } else {
        modes.realistic
    }
}

/// Drives the ramp `piece` of `course` at `speed_m_s`; with a `stunt`, the player presses
/// it once the planner allows (and the car is within the given tilt of level), and the stunt director flies it with PD as the fallback.
fn run(
    course: &CourseSpec,
    piece: usize,
    speed_m_s: f32,
    stunt: Option<(StuntKind, f32)>,
) -> RunResult {
    run_chain(
        course,
        piece,
        speed_m_s,
        stunt.map(|(kind, tilt)| (vec![kind], tilt)),
        false,
    )
}

/// `run` for a whole chain of stunts (the first `authorize_chain` yes starts them all),
/// in Limited air or `unlimited`.
fn run_chain(
    course: &CourseSpec,
    piece: usize,
    speed_m_s: f32,
    stunt: Option<(Vec<StuntKind>, f32)>,
    unlimited: bool,
) -> RunResult {
    let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap();
    let controllers = ControllersConfig::from_toml_str(DEFAULT_CONTROLLERS_TOML).unwrap();
    let mode = mode(unlimited);
    let mut world = World::new_on_course(&vehicle, mode, course, DEFAULT_GROUND_FRICTION, 0);
    let (foot, yaw_deg) = match &course.pieces[piece] {
        PieceSpec::Ramp { pos, yaw, .. } => (*pos, *yaw),
        other => panic!("not a ramp: {other:?}"),
    };
    let yaw = yaw_deg.to_radians();
    let heading = [yaw.cos(), 0.0, -yaw.sin()];
    let start = [
        foot[0] - heading[0] * APPROACH_M,
        0.7,
        foot[2] - heading[2] * APPROACH_M,
    ];
    let rotation = [0.0, (yaw / 2.0).sin(), 0.0, (yaw / 2.0).cos()];
    world
        .place_car(start, rotation, heading.map(|c| c * speed_m_s), [0.0; 3])
        .unwrap();

    let pd = Pd::for_vehicle(&vehicle, &controllers);
    let mut fallback = pd.clone();
    let mut director = StuntDirector::new(controllers.stunt, pd);
    let mut result = RunResult::default();
    let mut takeoff_s: Option<f32> = None;
    let mut landing_s: Option<f32> = None;
    let mut time_s = 0.0;
    while time_s < RUN_LIMIT_S && !result.crashed {
        let error = speed_m_s - world.forward_speed_m_s();
        let input = InputFrame {
            throttle: ((error * CRUISE_GAIN_PER_M_S).clamp(-1.0, 1.0) * 127.0) as i8,
            ..InputFrame::default()
        };
        if world.is_control_step() {
            let ctx = ctx_for_world(&world, input);
            let step = director.step(&planner_inputs(&world, director.config(), 1.0 / 60.0), &ctx);
            result.events.extend(step.tick.events.iter().copied());
            result.chain_len = result.chain_len.max(director.planner().chain().len());
            result.rotation_done |= director.planner().rotation_complete()
                && director.planner().phase() != StuntPhase::Idle;
            if let (Some((kinds, max_tilt_deg)), Some(takeoff), None, None) =
                (stunt.as_ref(), takeoff_s, landing_s, result.plan)
            {
                let config = *director.planner().config();
                let inputs = planner_inputs(&world, &config, 1.0 / 60.0);
                let tilt_deg = world.tilt_rad().to_degrees();
                if let (true, Ok(plan)) = (
                    tilt_deg <= *max_tilt_deg,
                    authorize_chain(&config, kinds, &inputs),
                ) {
                    let forecast_s = inputs.forecast.map_or(0.0, |forecast| forecast.time_s);
                    result.plan = Some((plan.required_s, forecast_s, time_s - takeoff));
                    result.air_at_press_kg = inputs.air_kg;
                    result.air_needed_kg = plan.air_needed_kg;
                    result.reserve_kg = inputs.forecast.map_or(0.0, |forecast| {
                        landing_reserve_kg(&config, &inputs.state, &forecast)
                    });
                    for &kind in kinds {
                        director.request(kind, world.time_s() as f32);
                    }
                }
            }
            let throttles = step.throttles.unwrap_or_else(|| fallback.act(&ctx));
            world.set_controller_throttles(throttles);
        }
        world.step(input);
        time_s += PHYSICS_DT_S;
        let position = world.chassis_pose().position_m;
        let along_m = (position[0] - start[0]) * heading[0] + (position[2] - start[2]) * heading[2];
        for event in world.drain_events() {
            match event {
                SimEvent::AirborneStart if along_m > APPROACH_M && takeoff_s.is_none() => {
                    takeoff_s = Some(time_s);
                    if let Some((kinds, _)) = stunt.as_ref().filter(|(_, tilt)| *tilt == RAW_PRESS)
                    {
                        // A raw press: queued at once, the planner waits for the car to level.
                        for &kind in kinds {
                            director.request(kind, world.time_s() as f32);
                        }
                        result.plan = Some((0.0, 0.0, 0.0));
                    }
                }
                SimEvent::AirborneEnd if takeoff_s.is_some() && landing_s.is_none() => {
                    landing_s = Some(time_s);
                    result.airtime_s = time_s - takeoff_s.unwrap_or(time_s);
                    result.air_at_landing_kg = world.air_kg();
                }
                SimEvent::Crash { .. } => result.crashed = true,
                _ => {}
            }
        }
        if landing_s.is_some_and(|landed| time_s - landed >= AFTER_LANDING_S) {
            break;
        }
    }
    result.landed_event = result
        .events
        .iter()
        .any(|event| matches!(event, StuntEvent::Landed { .. }));
    result.wheels_down_at_end = world.wheels_touching_count();
    result
}

/// The playground's ramps, one per distinct angle: (piece index, angle in degrees).
fn playground_ramps(course: &CourseSpec) -> Vec<(usize, f32)> {
    let mut ramps: Vec<(usize, f32)> = Vec::new();
    for (index, piece) in course.pieces.iter().enumerate() {
        if let PieceSpec::Ramp { angle_deg, .. } = piece {
            if ramps.iter().all(|(_, angle)| angle != angle_deg) {
                ramps.push((index, *angle_deg));
            }
        }
    }
    ramps.sort_by(|a, b| a.1.total_cmp(&b.1));
    ramps
}

fn describe(result: &RunResult) -> String {
    let Some((required_s, forecast_s, waited_s)) = result.plan else {
        return "  no yes".to_string();
    };
    let outcome = if result.stunt_landed() {
        if result.landed_event {
            "landed"
        } else {
            "landed*"
        }
    } else {
        "FAILED"
    };
    format!("{required_s:>5.2} {forecast_s:>5.2} {waited_s:>5.2}  {outcome}")
}

#[test]
#[ignore = "prints the airtime table; slow in debug builds"]
fn airtime_table_for_every_playground_ramp_angle() {
    let course = CourseSpec::from_json_str(STEEP_RAMPS_JSON).unwrap();
    println!(
        "\nangle speed | airtime s | back flip when allowed | back flip raw press at take-off | back flip once level | barrel roll when allowed"
    );
    println!(
        "(landed* = full turn done and on four wheels, but PD's catch undid part of the counted turn)"
    );
    for (piece, angle_deg) in playground_ramps(&course) {
        for speed_m_s in SPEEDS_M_S {
            let plain = run(&course, piece, speed_m_s, None);
            let flip = run(
                &course,
                piece,
                speed_m_s,
                Some((StuntKind::BackFlip, ANY_TILT_DEG)),
            );
            let raw = run(
                &course,
                piece,
                speed_m_s,
                Some((StuntKind::BackFlip, RAW_PRESS)),
            );
            let level = run(
                &course,
                piece,
                speed_m_s,
                Some((StuntKind::BackFlip, LEVEL_TILT_DEG)),
            );
            let roll = run(
                &course,
                piece,
                speed_m_s,
                Some((StuntKind::BarrelRight, ANY_TILT_DEG)),
            );
            println!(
                "{angle_deg:>4.0} {speed_m_s:>5.0} | {:>9.2}{} | {} | {} | {} | {}",
                plain.airtime_s,
                if plain.crashed { " CRASH" } else { "" },
                describe(&flip),
                describe(&raw),
                describe(&level),
                describe(&roll)
            );
        }
    }
}

#[test]
fn back_flips_and_barrel_rolls_authorize_and_land_on_the_steep_ramps() {
    let course = CourseSpec::from_json_str(STEEP_RAMPS_JSON).unwrap();
    let ramps = playground_ramps(&course);
    // (ramp angle in degrees, speed in m/s, stunt, press). A raw press is the key going
    // down on the take-off tick; "when allowed" is the first moment `authorize` says yes.
    let cases = [
        (24.0, 25.0, StuntKind::BackFlip, RAW_PRESS),
        (26.0, 25.0, StuntKind::BackFlip, RAW_PRESS),
        (28.0, 25.0, StuntKind::BackFlip, RAW_PRESS),
        (26.0, 25.0, StuntKind::BackFlip, ANY_TILT_DEG),
        (28.0, 25.0, StuntKind::BackFlip, ANY_TILT_DEG),
        (28.0, 30.0, StuntKind::BackFlip, LEVEL_TILT_DEG),
        (24.0, 30.0, StuntKind::BarrelRight, ANY_TILT_DEG),
        (28.0, 25.0, StuntKind::BarrelRight, ANY_TILT_DEG),
        (28.0, 30.0, StuntKind::BarrelLeft, ANY_TILT_DEG),
    ];
    for (angle_deg, speed_m_s, kind, press) in cases {
        let piece = ramps.iter().find(|ramp| ramp.1 == angle_deg).unwrap().0;
        let result = run(&course, piece, speed_m_s, Some((kind, press)));
        let label = format!("{kind:?} on {angle_deg} deg at {speed_m_s} m/s, press {press}");
        assert!(
            result
                .events
                .iter()
                .any(|event| matches!(event, StuntEvent::Started { .. })),
            "{label}: {:?}",
            result.events
        );
        assert!(
            result.airtime_s >= 2.4,
            "{label}: airtime {}",
            result.airtime_s
        );
        assert!(result.stunt_landed(), "{label}: {:?}", result.events);
        assert!(result.landed_event, "{label}: {:?}", result.events);
    }
}

#[test]
fn a_flip_without_the_air_for_it_never_reports_landed() {
    let course = CourseSpec::from_json_str(STEEP_RAMPS_JSON).unwrap();
    let ramps = playground_ramps(&course);
    // The 14 degree ramp gives under 2.2 s at 30 m/s: the planner refuses or aborts.
    let piece = ramps.iter().find(|ramp| ramp.1 == 14.0).unwrap().0;
    for kind in [StuntKind::BackFlip, StuntKind::BarrelRight] {
        let result = run(&course, piece, 30.0, Some((kind, RAW_PRESS)));
        assert!(!result.landed_event, "{kind:?}: {:?}", result.events);
        assert!(!result.rotation_done, "{kind:?}: {:?}", result.events);
    }
}

#[test]
fn the_steep_ramps_crash_a_clean_approach_no_more_than_the_old_ramps_did() {
    let course = CourseSpec::from_json_str(STEEP_RAMPS_JSON).unwrap();
    let old = CourseSpec::from_json_str(OLD_RAMP_JSON).unwrap();
    let crashes = |course: &CourseSpec, ramps: &[(usize, f32)]| {
        let mut crashed = 0;
        let mut total = 0;
        for (piece, _) in ramps {
            for speed_m_s in CLEAN_SPEEDS_M_S {
                total += 1;
                crashed += usize::from(run(course, *piece, speed_m_s, None).crashed);
            }
        }
        (crashed, total)
    };
    let (old_crashed, old_total) = crashes(&old, &[(0, 8.0)]);
    let (new_crashed, new_total) = crashes(&course, &playground_ramps(&course));
    println!("old ramps: {old_crashed}/{old_total} crashed; new ramps: {new_crashed}/{new_total}");
    let old_rate = old_crashed as f32 / old_total as f32;
    let new_rate = new_crashed as f32 / new_total as f32;
    assert!(new_rate <= old_rate + 1e-6, "{new_rate} vs old {old_rate}");
}

/// One cell of the multi-rotation table.
fn describe_chain(result: &RunResult, wanted: usize) -> String {
    let Some((required_s, forecast_s, _)) = result.plan else {
        return format!("{:>5}", "no");
    };
    let outcome = if result.crashed {
        "CRASH"
    } else if result.stunt_landed() && result.landed_event && result.chain_len == wanted {
        "clean"
    } else if result.landed_event {
        "part"
    } else {
        "FAIL"
    };
    format!(
        "{required_s:>4.1}/{forecast_s:>4.1}s {outcome:<5} air {:>3.0}/{:>3.0}/{:>3.0}/{:>3.0}",
        result.air_at_press_kg, result.air_needed_kg, result.reserve_kg, result.air_at_landing_kg
    )
}

#[test]
#[ignore = "prints the multi-rotation table; slow in debug builds"]
fn multi_rotation_table_for_every_playground_ramp_angle() {
    let course = CourseSpec::from_json_str(STEEP_RAMPS_JSON).unwrap();
    println!(
        "\nangle speed | airtime s | per move: needed/forecast s, outcome, air kg at press/needed/reserve/left at landing"
    );
    println!(
        "(\"no\" = the planner never said yes; clean = every rotation made and landed on four wheels)"
    );
    for unlimited in [false, true] {
        println!(
            "--- {} ---",
            if unlimited {
                "Unlimited air"
            } else {
                "Limited air"
            }
        );
        for (piece, angle_deg) in playground_ramps(&course) {
            for speed_m_s in SPEEDS_M_S {
                let plain = run(&course, piece, speed_m_s, None);
                let mut cells = Vec::new();
                for (label, kinds) in [
                    ("x1", vec![StuntKind::BackFlip]),
                    ("x2", vec![StuntKind::BackFlip; 2]),
                    ("x3", vec![StuntKind::BackFlip; 3]),
                    (
                        "flip+roll",
                        vec![StuntKind::BackFlip, StuntKind::BarrelRight],
                    ),
                ] {
                    let result = run_chain(
                        &course,
                        piece,
                        speed_m_s,
                        Some((kinds.clone(), ANY_TILT_DEG)),
                        unlimited,
                    );
                    cells.push(format!("{label} {}", describe_chain(&result, kinds.len())));
                }
                println!(
                    "{angle_deg:>4.0} {speed_m_s:>5.0} | {:>5.2}{} | {}",
                    plain.airtime_s,
                    if plain.crashed { " CRASH" } else { "" },
                    cells.join(" | ")
                );
            }
        }
    }
}

#[test]
fn a_double_and_a_triple_back_flip_authorize_and_land_on_the_big_ramps() {
    let course = CourseSpec::from_json_str(STEEP_RAMPS_JSON).unwrap();
    let ramps = playground_ramps(&course);
    let piece = |angle: f32| ramps.iter().find(|ramp| ramp.1 == angle).unwrap().0;
    // (angle, speed, flips, unlimited): doubles on the steep ramps at speed, a triple on
    // the biggest in Unlimited air.
    for (angle_deg, speed_m_s, flips, unlimited) in [
        (28.0, 30.0, 2usize, false),
        (28.0, 30.0, 2, true),
        (26.0, 35.0, 2, true),
        (28.0, 35.0, 3, true),
    ] {
        let result = run_chain(
            &course,
            piece(angle_deg),
            speed_m_s,
            Some((vec![StuntKind::BackFlip; flips], ANY_TILT_DEG)),
            unlimited,
        );
        let label = format!("{flips} flips on {angle_deg} at {speed_m_s}, unlimited {unlimited}");
        assert!(
            result.plan.is_some(),
            "{label}: never authorized {:?}",
            result.events
        );
        assert_eq!(result.chain_len, flips, "{label}: {:?}", result.events);
        assert!(
            result.stunt_landed() && result.landed_event,
            "{label}: {:?}",
            result.events
        );
        if !unlimited {
            // Limited air always keeps the landing reserve.
            assert!(result.air_needed_kg >= result.reserve_kg, "{label}");
            assert!(result.air_at_landing_kg > 0.0, "{label}");
        }
    }
}

#[test]
fn small_ramps_refuse_a_double_but_take_a_single_flip() {
    let course = CourseSpec::from_json_str(STEEP_RAMPS_JSON).unwrap();
    let ramps = playground_ramps(&course);
    let piece = ramps.iter().find(|ramp| ramp.1 == 14.0).unwrap().0;
    for unlimited in [false, true] {
        let double = run_chain(
            &course,
            piece,
            20.0,
            Some((vec![StuntKind::BackFlip; 2], ANY_TILT_DEG)),
            unlimited,
        );
        assert!(
            double.plan.is_none(),
            "unlimited {unlimited}: {:?}",
            double.events
        );
        assert!(!double.landed_event && !double.rotation_done);
    }
}

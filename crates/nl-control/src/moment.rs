//! Flying a play moment (docs/contracts/play-moments.md) with a controller: whether it
//! landed, and whether the AI ever had the nozzles. The sharing server and training use
//! it to tell which moments are worth keeping.

use nl_rules::checkpoint::PlaceCarError;
use nl_rules::conventions::NOZZLE_COUNT;
use nl_rules::modes::ModesConfig;
use nl_rules::play_moment::PlayMoment;
use nl_rules::scenarios::ScenariosConfig;
use nl_rules::vehicle_config::VehicleConfig;
use nl_sim::episode::{Episode, EpisodeStatus};

use crate::eval::step_episode;
use crate::{Controller, ControllerKind};

/// How one flight of a moment went.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct MomentFlight {
    /// The episode succeeded: on its wheels and held there, with no crash.
    pub landed: bool,
    /// The AI (alone, or through the Hybrid) flew on at least one control step.
    pub ai_had_nozzles: bool,
}

impl MomentFlight {
    /// The contract's "useful", for a flight by the shipped Hybrid: it failed and the AI
    /// had the nozzles, so training the policy could help.
    pub fn is_useful(&self) -> bool {
        !self.landed && self.ai_had_nozzles
    }
}

/// Replays `moment` to the end with `controller` flying, hands off.
pub fn fly_moment(
    vehicle: &VehicleConfig,
    modes: &ModesConfig,
    scenarios: &ScenariosConfig,
    moment: &PlayMoment,
    controller: &mut ControllerKind,
) -> Result<MomentFlight, PlaceCarError> {
    let episode = Episode::start_from_moment(vehicle, modes, scenarios, moment)?;
    Ok(fly_to_end(episode, moment.seed(), controller))
}

/// Runs `episode` to its end with `controller` (reset for `seed` first), noting whether
/// the AI ever had the nozzles. Practice uses it for moments and ordinary starts alike.
pub fn fly_to_end(
    mut episode: Episode,
    seed: u64,
    controller: &mut ControllerKind,
) -> MomentFlight {
    controller.reset(seed);
    let mut throttles = [0.0; NOZZLE_COUNT];
    let mut ai_had_nozzles = false;
    loop {
        let status = step_episode(&mut episode, controller, &mut throttles);
        ai_had_nozzles |= ai_has_nozzles(controller);
        if status != EpisodeStatus::Running {
            return MomentFlight {
                landed: status == EpisodeStatus::Succeeded,
                ai_had_nozzles,
            };
        }
    }
}

/// Whether the AI's throttles went out on the latest control step.
fn ai_has_nozzles(controller: &ControllerKind) -> bool {
    match controller {
        ControllerKind::Ai(_) => true,
        ControllerKind::Hybrid(hybrid) => hybrid.ai_in_control(),
        ControllerKind::Off(_) | ControllerKind::Pd(_) | ControllerKind::Manual(_) => false,
    }
}

#[cfg(test)]
mod tests {
    // Test helpers may panic on bad setup; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]
    use nl_rules::conventions::DEFAULT_GROUND_FRICTION;
    use nl_rules::modes::DEFAULT_MODES_TOML;
    use nl_rules::play_moment::{MomentCourse, MomentMode};
    use nl_rules::provenance::default_physics_hash;
    use nl_rules::scenarios::DEFAULT_SCENARIOS_TOML;
    use nl_rules::vehicle_config::DEFAULT_VEHICLE_TOML;
    use nl_rules::wind::WindLevel;
    use nl_sim::play_moment::moment_of_world;
    use nl_sim::world::World;
    use serde_json::{Value, json};

    use super::*;
    use crate::build_controller;
    use crate::config::DEFAULT_CONTROLLERS_TOML;

    struct Setup {
        vehicle: VehicleConfig,
        modes: ModesConfig,
        scenarios: ScenariosConfig,
    }

    fn setup() -> Setup {
        Setup {
            vehicle: VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap(),
            modes: ModesConfig::from_toml_str(DEFAULT_MODES_TOML).unwrap(),
            scenarios: ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML).unwrap(),
        }
    }

    /// A moment `height_m` up with `rotation`, on the playground in a storm.
    fn moment(height_m: f32, rotation: &str) -> PlayMoment {
        let text = format!(
            r#"{{"v":1,"physics_hash":"{}","course":"playground","mode":"realistic",
            "wind":{{"level":"storm","yaw_rad":1.0}},"position_m":[0,{height_m},0],
            "rotation_xyzw":{rotation},"velocity_m_s":[4,0,1],"spin_rad_s":[1,0,0],
            "air_kg":200}}"#,
            default_physics_hash()
        );
        PlayMoment::from_json(&text).unwrap()
    }

    fn controller(setup: &Setup, name: &str) -> ControllerKind {
        let policy = include_str!("../../../models/policy.json");
        build_controller(
            name,
            &setup.vehicle,
            setup.modes.realistic,
            DEFAULT_CONTROLLERS_TOML,
            Some(policy),
        )
        .unwrap()
    }

    fn fly(setup: &Setup, moment: &PlayMoment, name: &str) -> MomentFlight {
        let mut controller = controller(setup, name);
        fly_moment(
            &setup.vehicle,
            &setup.modes,
            &setup.scenarios,
            moment,
            &mut controller,
        )
        .unwrap()
    }

    /// The whole of one Hybrid replay: its row and the car's state at the end.
    fn replay(setup: &Setup, moment: &PlayMoment) -> (String, [f32; 3]) {
        let mut episode =
            Episode::start_from_moment(&setup.vehicle, &setup.modes, &setup.scenarios, moment)
                .unwrap();
        let mut controller = controller(setup, "hybrid");
        controller.reset(moment.seed());
        let mut throttles = [0.0; NOZZLE_COUNT];
        while step_episode(&mut episode, &mut controller, &mut throttles) == EpisodeStatus::Running
        {
        }
        let row = serde_json::to_string(&episode.result()).unwrap();
        (row, episode.world().chassis_pose().position_m)
    }

    #[test]
    fn a_moment_replays_identically_twice() {
        let setup = setup();
        let moment = moment(12.0, "[0.866025404,0,0,0.5]");

        assert_eq!(replay(&setup, &moment), replay(&setup, &moment));
    }

    #[test]
    fn a_replay_starts_as_the_moment_says() {
        let setup = setup();
        let moment = moment(12.0, "[0.866025404,0,0,0.5]");

        let episode =
            Episode::start_from_moment(&setup.vehicle, &setup.modes, &setup.scenarios, &moment)
                .unwrap();

        let world = episode.world();
        assert_eq!(world.chassis_pose().position_m, moment.position_m);
        assert_eq!(world.air_kg(), 200.0);
        assert_eq!(world.mode(), setup.modes.realistic);
        assert_eq!(world.wind_direction_yaw_rad(), 1.0);
        assert!(world.wind_m_s() != [0.0; 3]);
        assert_eq!(episode.result().seed, moment.seed());
    }

    #[test]
    fn a_low_level_moment_lands_and_the_ai_is_never_asked() {
        let setup = setup();

        let flight = fly(&setup, &moment(1.0, "[0,0,0,1]"), "hybrid");

        assert!(flight.landed);
        assert!(!flight.ai_had_nozzles);
        assert!(!flight.is_useful());
    }

    #[test]
    fn an_upside_down_drop_with_no_height_is_useful_to_train_on() {
        let setup = setup();

        let flight = fly(&setup, &moment(2.0, "[1,0,0,0]"), "hybrid");

        assert!(!flight.landed);
        assert!(flight.ai_had_nozzles);
        assert!(flight.is_useful());
    }

    #[test]
    fn pd_alone_never_counts_as_the_ai() {
        let setup = setup();

        let flight = fly(&setup, &moment(2.0, "[1,0,0,0]"), "pd");

        assert!(!flight.ai_had_nozzles);
    }

    /// The good text of `moment(12.0, ...)` as a value, with `mode` and `wind_level`.
    fn text_of(mode: &str, wind_level: &str) -> Value {
        json!({
            "v": 1, "physics_hash": default_physics_hash(), "course": "playground",
            "mode": mode, "wind": {"level": wind_level, "yaw_rad": 1.0},
            "position_m": [0.0, 12.0, 0.0], "rotation_xyzw": [0.866025404, 0.0, 0.0, 0.5],
            "velocity_m_s": [4.0, 0.0, 1.0], "spin_rad_s": [1.0, 0.0, 0.0], "air_kg": 200.0
        })
    }

    /// `text` with the value at the JSON pointer `field` replaced.
    fn with(text: &Value, field: &str, value: Value) -> PlayMoment {
        let mut text = text.clone();
        *text.pointer_mut(field).unwrap() = value;
        PlayMoment::from_json(&text.to_string()).unwrap()
    }

    fn read_moment(text: &Value) -> PlayMoment {
        PlayMoment::from_json(&text.to_string()).unwrap()
    }

    /// Where a Hybrid flight of `moment` ends, and how it went.
    fn end_of_flight(setup: &Setup, moment: &PlayMoment) -> ([f32; 3], f32, MomentFlight) {
        let mut episode =
            Episode::start_from_moment(&setup.vehicle, &setup.modes, &setup.scenarios, moment)
                .unwrap();
        let mut controller = controller(setup, "hybrid");
        controller.reset(moment.seed());
        let mut throttles = [0.0; NOZZLE_COUNT];
        while step_episode(&mut episode, &mut controller, &mut throttles) == EpisodeStatus::Running
        {
        }
        let position_m = episode.world().chassis_pose().position_m;
        let air_used_kg = episode.world().air_used_kg();
        (position_m, air_used_kg, fly(setup, moment, "hybrid"))
    }

    /// The two texts name one moment, and so one flight. The replay itself must also
    /// ignore the difference: `raw` puts it back into the moment that was read.
    fn assert_same_moment(
        setup: &Setup,
        first: &PlayMoment,
        second: &PlayMoment,
        raw: impl Fn(&mut PlayMoment),
    ) {
        assert_eq!(first.id(), second.id());
        let mut unread = first.clone();
        raw(&mut unread);
        assert_ne!(&unread, first, "the raw difference is no difference");
        assert_eq!(end_of_flight(setup, &unread), end_of_flight(setup, second));
    }

    #[test]
    fn with_unlimited_air_the_tank_is_no_part_of_a_moment() {
        let setup = setup();
        let text = text_of("arcade", "off");

        let full = with(&text, "/air_kg", json!(260.0));
        let low = with(&text, "/air_kg", json!(5.0));

        assert_eq!(full.air_kg, 260.0);
        assert_same_moment(&setup, &full, &low, |moment| moment.air_kg = 5.0);
    }

    #[test]
    fn with_the_wind_off_its_direction_is_no_part_of_a_moment() {
        let setup = setup();
        let text = text_of("realistic", "off");

        let east = with(&text, "/wind/yaw_rad", json!(0.0));
        let other = with(&text, "/wind/yaw_rad", json!(2.5));

        assert_same_moment(&setup, &east, &other, |moment| moment.wind.yaw_rad = 2.5);
    }

    #[test]
    fn a_rotation_and_its_negative_are_one_moment() {
        let setup = setup();
        let text = text_of("arcade", "off");

        let first = read_moment(&text);
        let negated = with(
            &text,
            "/rotation_xyzw",
            json!([-0.866025404, 0.0, 0.0, -0.5]),
        );

        assert_same_moment(&setup, &first, &negated, |moment| {
            moment.rotation_xyzw = moment.rotation_xyzw.map(|part| -part);
        });
    }

    #[test]
    fn a_negative_zero_is_no_other_moment() {
        let text = text_of("realistic", "storm");

        let negative = with(&text, "/velocity_m_s", json!([4.0, -0.0, 1.0]));

        assert_eq!(negative.id(), read_moment(&text).id());
    }

    #[test]
    fn what_a_replay_reads_still_changes_the_id() {
        let realistic = text_of("realistic", "storm");
        let id = read_moment(&realistic).id();

        // Limited air: the tank matters. Wind on: its direction matters.
        assert_ne!(with(&realistic, "/air_kg", json!(5.0)).id(), id);
        assert_ne!(with(&realistic, "/wind/yaw_rad", json!(2.5)).id(), id);
        assert_ne!(with(&realistic, "/wind/level", json!("off")).id(), id);
        assert_ne!(with(&realistic, "/mode", json!("arcade")).id(), id);
        assert_ne!(
            with(&realistic, "/velocity_m_s", json!([4.0, 0.0, -1.0])).id(),
            id
        );
    }

    #[test]
    fn a_captured_moment_is_canonical() {
        let setup = setup();
        // A car in Arcade with what Realistic left in the tank, the wind off but turned.
        let mut world = World::new_on_flat_ground(
            &setup.vehicle,
            setup.modes.realistic,
            DEFAULT_GROUND_FRICTION,
            0,
        );
        world.set_wind(setup.scenarios.wind.off, 2.5);
        world.set_air_kg(50.0);
        world.set_mode(setup.modes.arcade);
        assert_eq!(world.air_kg(), 50.0);

        let captured = moment_of_world(
            &world,
            MomentCourse::Flat,
            MomentMode::Arcade,
            WindLevel::Off,
        )
        .unwrap();

        assert_eq!(captured.air_kg, 260.0);
        assert_eq!(captured.wind.yaw_rad, 0.0);
        assert_eq!(
            PlayMoment::from_json(&captured.to_json()).unwrap(),
            captured
        );
    }
}

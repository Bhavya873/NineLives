//! Flying a play moment (docs/contracts/play-moments.md) with a controller: whether it
//! landed, and whether the AI ever had the nozzles. The sharing server and training use
//! it to tell which moments are worth keeping.

use nl_sim::conventions::NOZZLE_COUNT;
use nl_sim::episode::{Episode, EpisodeStatus};
use nl_sim::modes::ModesConfig;
use nl_sim::play_moment::PlayMoment;
use nl_sim::scenarios::ScenariosConfig;
use nl_sim::vehicle_config::VehicleConfig;
use nl_sim::world::PlaceCarError;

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
    use nl_sim::modes::DEFAULT_MODES_TOML;
    use nl_sim::provenance::default_physics_hash;
    use nl_sim::scenarios::DEFAULT_SCENARIOS_TOML;
    use nl_sim::vehicle_config::DEFAULT_VEHICLE_TOML;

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
}

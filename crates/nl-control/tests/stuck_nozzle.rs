//! A stuck nozzle (domain randomization, SPEC §9.8) is a fault the controller is not told
//! about: from the same state, PD plans with the same actuator model and asks for the same
//! throttles with and without it.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

use nl_control::config::DEFAULT_CONTROLLERS_TOML;
use nl_control::{Controller, build_controller};
use nl_rules::conventions::NOZZLE_COUNT;
use nl_rules::input::InputFrame;
use nl_rules::modes::{DEFAULT_MODES_TOML, ModesConfig};
use nl_rules::randomization::{CarChange, EpisodeVariation};
use nl_rules::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig, Stage};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};
use nl_sim::control::ctx_for_episode;
use nl_sim::episode::Episode;

#[test]
fn pd_is_not_told_which_nozzle_is_stuck() {
    let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap();
    let mode = ModesConfig::from_toml_str(DEFAULT_MODES_TOML)
        .unwrap()
        .realistic;
    let scenarios = ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML).unwrap();
    let pd = build_controller("pd", &vehicle, DEFAULT_CONTROLLERS_TOML, None).unwrap();
    // What PD is told the valves would do, and what it then asks for.
    let plan = |variation: &EpisodeVariation| {
        let mut episode = Episode::start(variation, &scenarios, Stage::A, 4).unwrap();
        let told = episode
            .actuator_state()
            .unwrap()
            .predict([1.0; NOZZLE_COUNT]);
        let throttles = pd
            .clone()
            .act(&ctx_for_episode(&mut episode, InputFrame::default()));
        (told, throttles)
    };
    let healthy = EpisodeVariation::none(&vehicle, mode);
    let wanted = plan(&healthy);

    for nozzle in 0..NOZZLE_COUNT {
        let mut stuck = healthy.clone();
        stuck.apply(CarChange::StuckNozzle(nozzle)).unwrap();

        assert_eq!(plan(&stuck), wanted, "nozzle {nozzle} stuck");
    }
}

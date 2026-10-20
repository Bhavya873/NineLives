//! PD as a teacher for behaviour cloning (SPEC §9.1, M7): a training env labels each
//! observation with PD acting on `TrainingEnv::controller_state`, as `nl-py`'s
//! `BatchedSim.pd_actions` does. Driving the env with those labels must replay eval's
//! PD episode, so the labels are exactly what the eval baseline does.

// Test helpers may panic on bad setup; that is a test failure, not a library bug.
#![allow(clippy::unwrap_used)]

use nl_control::config::{ControllersConfig, DEFAULT_CONTROLLERS_TOML};
use nl_control::eval::run_episode;
use nl_control::{ControlCtx, Controller, Pd};
use nl_sim::conventions::NOZZLE_COUNT;
use nl_sim::episode::EpisodeResult;
use nl_sim::input::InputFrame;
use nl_sim::modes::{DEFAULT_MODES_TOML, ModeParams, ModesConfig};
use nl_sim::obs::Observation;
use nl_sim::randomization::EpisodeVariation;
use nl_sim::reward::{DEFAULT_REWARD_TOML, RewardConfig};
use nl_sim::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig, Stage};
use nl_sim::training::{TrainingConfig, TrainingEnv};
use nl_sim::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};

fn vehicle() -> VehicleConfig {
    VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).unwrap()
}

fn realistic() -> ModeParams {
    ModesConfig::from_toml_str(DEFAULT_MODES_TOML)
        .unwrap()
        .realistic
}

fn scenarios() -> ScenariosConfig {
    ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML).unwrap()
}

fn pd() -> Pd {
    let config = ControllersConfig::from_toml_str(DEFAULT_CONTROLLERS_TOML).unwrap();
    Pd::for_vehicle(&vehicle(), realistic(), &config)
}

/// PD's action label (2·throttle − 1) for the env's latest observation.
fn pd_label(pd: &mut Pd, env: &TrainingEnv, observation: Observation) -> [f32; NOZZLE_COUNT] {
    let ctx = ControlCtx {
        input: InputFrame::default(),
        state: env.controller_state(),
        observation,
    };
    let mut action = [0.0; NOZZLE_COUNT];
    for (index, throttle) in pd.act(&ctx).iter().enumerate() {
        action[index] = 2.0 * throttle - 1.0;
    }
    action
}

/// One training episode of `stage` (hardest level) from `seed`, driven by PD's labels.
fn episode_driven_by_labels(stage: Stage, level: u32, seed: u64) -> EpisodeResult {
    let config = TrainingConfig {
        vehicle: vehicle(),
        mode: realistic(),
        scenarios: scenarios(),
        reward: RewardConfig::from_toml_str(DEFAULT_REWARD_TOML).unwrap(),
        randomize: false,
    };
    let mut env = TrainingEnv::new(config, stage);
    env.set_stage_and_level(stage, level);
    let mut observation = env.reset(seed).unwrap();
    let mut teacher = pd();
    teacher.reset(seed);
    loop {
        let action = pd_label(&mut teacher, &env, observation);
        let outcome = env.step(action).unwrap();
        if let Some(finished) = outcome.finished {
            return finished.result;
        }
        observation = outcome.observation;
    }
}

/// The same episode as eval runs it with PD.
fn eval_episode(stage: Stage, seed: u64) -> EpisodeResult {
    let variation = EpisodeVariation::none(&vehicle(), realistic());
    let mut controller = pd();
    run_episode(&variation, &scenarios(), stage, &mut controller, seed).unwrap()
}

#[test]
fn driving_with_pd_labels_replays_the_eval_pd_episode() {
    let hardest_a_level = scenarios().level_count(Stage::A) - 1;
    let cases = [(Stage::A, hardest_a_level), (Stage::B, 0), (Stage::C, 0)];
    for (stage, level) in cases {
        for seed in 1_000_000..1_000_004 {
            let labelled = episode_driven_by_labels(stage, level, seed);
            let eval = eval_episode(stage, seed);

            // Outcome fields only: 2·throttle − 1 and back loses a few float bits, so
            // touchdown speeds differ in the sixth digit.
            let case = format!("{stage:?} seed {seed}");
            assert_eq!(labelled.success, eval.success, "{case}");
            assert_eq!(labelled.crash_cause, eval.crash_cause, "{case}");
            assert_eq!(labelled.saves, eval.saves, "{case}");
            assert_eq!(labelled.hard_landings, eval.hard_landings, "{case}");
            assert_eq!(labelled.duration_s, eval.duration_s, "{case}");
        }
    }
}

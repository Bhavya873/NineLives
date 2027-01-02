//! One reinforcement-learning environment (SPEC §9.1): the policy's action in, the
//! observation, reward and end flags out, one control step (2 physics steps) at a time.
//! It steps `episode::Episode`, so success, crash and time limit mean what they mean
//! in eval. `nl-py`'s `BatchedSim` runs many of these side by side; nothing about the
//! reward or the episode rules lives in Python (CONTRIBUTING.md golden rule 1).

use rand::RngExt;
use serde::Serialize;

use crate::episode::{Episode, EpisodeResult, EpisodeStatus, HeldButtons};
use crate::world::World;
use nl_rules::actuator_model::ActuatorState;
use nl_rules::car_state::{CarState, Touchdown};
use nl_rules::checkpoint::PlaceCarError;
use nl_rules::conventions::{NOZZLE_COUNT, PHYSICS_DT_S, throttles_from_action};
use nl_rules::driving_stages::{pick_weighted, stream_rng};
use nl_rules::external::{PhysicsCommand, PhysicsSample};
use nl_rules::forecast::LandingView;
use nl_rules::modes::ModeParams;
use nl_rules::obs::{OBS_DIM, Observation};
use nl_rules::play_starts::PlayStarts;
use nl_rules::randomization::EpisodeVariation;
use nl_rules::reward::{RewardConfig, RewardTerms, StepSummary, reward_terms};
use nl_rules::scenario::{next_training_seed, training_seed};
use nl_rules::scenario_gen::generate_scenario;
use nl_rules::scenario_verdict::{ScenarioVerdict, judge_scenario};
use nl_rules::scenarios::{ScenariosConfig, Stage};
use nl_rules::vehicle_config::VehicleConfig;

/// The ChaCha8 stream of the episode seed that picks the episode's stage from the mix.
const STAGE_PICK_RNG_STREAM: u64 = 8;
/// ChaCha8 stream that decides whether a training episode is randomized
/// (`randomize_share`).
const RANDOMIZE_PICK_RNG_STREAM: u64 = 11;
/// The most impossible training seeds passed over before a reset gives up, so that a
/// catalogue nothing can save is an error and not an endless search.
const MAX_IMPOSSIBLE_IN_A_ROW: u32 = 100;

/// One stage in the training mix (SPEC §9.9): how often it comes up and at which
/// curriculum level.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StageChoice {
    /// The stage.
    pub stage: Stage,
    /// Its relative chance (zero or more).
    pub weight: f32,
    /// Its curriculum level.
    pub level: u32,
}

/// Everything a training environment is built from.
#[derive(Debug, Clone)]
pub struct TrainingConfig {
    /// The car (vehicle.toml).
    pub vehicle: VehicleConfig,
    /// The physics preset episodes run in.
    pub mode: ModeParams,
    /// Starts and episode rules (scenarios.toml).
    pub scenarios: ScenariosConfig,
    /// Reward weights (reward.toml).
    pub reward: RewardConfig,
    /// Draw each episode's car and world from `scenarios.randomization` (SPEC §9.8).
    /// Training turns this on; eval leaves it off.
    pub randomize: bool,
    /// With `randomize`, the share of episodes randomized (0..=1); the rest run on the
    /// plain car and world, as the game does. 1 randomizes every episode.
    pub randomize_share: f32,
}

/// What one control step produced.
#[derive(Debug, Clone, PartialEq)]
pub struct StepOutcome {
    /// What the policy sees next.
    pub observation: Observation,
    /// The reward for this step, term by term (`terms.total()` is what PPO gets).
    pub terms: RewardTerms,
    /// The episode ended by its own rules: success or crash (SPEC §9.5).
    pub terminated: bool,
    /// The episode was cut off by the time limit.
    pub truncated: bool,
    /// The finished episode's row, when it ended on this step.
    pub finished: Option<FinishedEpisode>,
}

/// A finished episode: the eval row plus what training logs per episode. As JSON it is
/// one flat object: the `EpisodeResult` fields plus `stage`, `level` and `control_steps`.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct FinishedEpisode {
    /// The same row the eval runner writes.
    #[serde(flatten)]
    pub result: EpisodeResult,
    /// Which stage it was.
    pub stage: Stage,
    /// Its curriculum level.
    pub level: u32,
    /// How many control steps it lasted.
    pub control_steps: u32,
    /// The id of the play moment it started from; left out of the JSON for an ordinary
    /// start.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub play_moment: Option<String>,
}

/// What happened to the episode during one control step, for the reward.
#[derive(Debug, Clone, Copy)]
struct StepEvents {
    saved: bool,
    crashed: bool,
    succeeded: bool,
    hard_landings: u32,
}

/// The episode's counters as a control step began, which its reward is measured from.
#[derive(Debug, Clone, Copy)]
pub struct ControlStart {
    saves: u32,
    hard_landings: u32,
    air_used_kg: f32,
}

/// A running training environment. Call `reset` before the first `step`.
pub struct TrainingEnv {
    config: TrainingConfig,
    /// The stages (with levels and weights) the next `reset` picks from.
    mix: Vec<StageChoice>,
    /// The stage and level the running episode was started with.
    stage: Stage,
    level: u32,
    episode: Option<Episode>,
    /// Shared play moments some episodes start from.
    play: Option<PlayStarts>,
    /// The id of the moment the running episode started from.
    play_moment: Option<String>,
    /// What a controller saw with the latest observation: the same noisy car state and
    /// observation (`Episode::controller_view`), so a base controller such as PD can act
    /// on exactly what the policy acted on (residual control).
    view: (CarState, Observation),
    /// The throttles of the last control step (for the smoothness cost).
    previous_throttles: [f32; NOZZLE_COUNT],
    /// How long nothing (wheels, body or roof) has touched anything, in s.
    flying_s: f32,
    control_steps: u32,
    /// The impossible seeds passed over since `take_rejected_seeds`.
    rejected_seeds: Vec<u64>,
}

impl TrainingEnv {
    /// An environment that will run `stage` at curriculum level 0.
    pub fn new(config: TrainingConfig, stage: Stage) -> TrainingEnv {
        TrainingEnv {
            config,
            mix: vec![StageChoice {
                stage,
                weight: 1.0,
                level: 0,
            }],
            stage,
            level: 0,
            episode: None,
            play: None,
            play_moment: None,
            view: (CarState::default(), [0.0; OBS_DIM]),
            previous_throttles: [0.0; NOZZLE_COUNT],
            flying_s: 0.0,
            control_steps: 0,
            rejected_seeds: Vec::new(),
        }
    }

    /// Chooses the stage and curriculum level for the episodes that start after this
    /// (the running episode keeps the ones it started with).
    pub fn set_stage_and_level(&mut self, stage: Stage, level: u32) {
        self.mix = vec![StageChoice {
            stage,
            weight: 1.0,
            level,
        }];
    }

    /// Chooses the stages the episodes that start after this pick from: each episode
    /// draws one by weight from its own seed (SPEC §9.9), so the same seed always gets
    /// the same stage. Refuses an empty mix or weights that are negative or all zero.
    pub fn set_stage_mix(&mut self, mix: Vec<StageChoice>) -> Result<(), String> {
        let total: f32 = mix.iter().map(|choice| choice.weight).sum();
        let all_valid = mix.iter().all(|c| c.weight.is_finite() && c.weight >= 0.0);
        if mix.is_empty() || !all_valid || total <= 0.0 {
            return Err(
                "stage mix: give at least one stage, with weights of zero or more and not all zero"
                    .to_string(),
            );
        }
        self.mix = mix;
        Ok(())
    }

    /// Makes a share of the episodes that start after this begin from a play moment. Such
    /// an episode runs under Stage A's rules and is reported as Stage A, level 0, with the
    /// moment's id.
    pub fn set_play_starts(&mut self, play: PlayStarts) {
        self.play = Some(play);
    }

    /// The stage and level of the episode with `seed`.
    fn pick_stage(&self, seed: u64) -> (Stage, u32) {
        if let [only] = self.mix.as_slice() {
            return (only.stage, only.level);
        }
        let weights: Vec<f32> = self.mix.iter().map(|choice| choice.weight).collect();
        let mut rng = stream_rng(seed, STAGE_PICK_RNG_STREAM);
        let choice = pick_weighted(&self.mix, &weights, &mut rng);
        (choice.stage, choice.level)
    }

    /// Starts a new episode from `seed` and returns its first observation. On an
    /// error there is no running episode until the next successful `reset`. A stage G
    /// seed must be in the training or validation block and not impossible.
    pub fn reset(&mut self, seed: u64) -> Result<Observation, PlaceCarError> {
        let (stage, level) = self.pick_stage(seed);
        self.start(seed, stage, level)
    }

    /// `reset` for a seed drawn from any 64-bit generator, as training's are: a stage G
    /// episode takes the training seed that the draw stands for, or the next one that is
    /// not impossible.
    pub fn reset_drawn(&mut self, drawn: u64) -> Result<Observation, PlaceCarError> {
        let (stage, level) = self.pick_stage(drawn);
        if stage != Stage::G {
            return self.start(drawn, stage, level);
        }
        let first = training_seed(drawn);
        let mut seed = first;
        for _ in 0..MAX_IMPOSSIBLE_IN_A_ROW {
            match self.start(seed, stage, level) {
                Err(PlaceCarError::ImpossibleScenario { .. }) => {
                    self.rejected_seeds.push(seed);
                    seed = next_training_seed(seed);
                }
                started => return started,
            }
        }
        Err(PlaceCarError::Scenario(format!(
            "obstacles.toml: the {MAX_IMPOSSIBLE_IN_A_ROW} training scenarios from seed {first} \
             are all impossible; change the obstacles so that some can be saved"
        )))
    }

    /// The impossible seeds `reset_drawn` has passed over since the last call.
    pub fn take_rejected_seeds(&mut self) -> Vec<u64> {
        std::mem::take(&mut self.rejected_seeds)
    }

    fn start(
        &mut self,
        seed: u64,
        mut stage: Stage,
        mut level: u32,
    ) -> Result<Observation, PlaceCarError> {
        self.episode = None;
        let moment = self
            .play
            .as_ref()
            .and_then(|play| Some((play, play.pick(seed)?)));
        let (mut episode, play_moment) = match moment {
            Some((play, moment)) => {
                (stage, level) = (Stage::A, 0);
                let episode = Episode::start_from_moment(
                    &self.config.vehicle,
                    play.modes(),
                    &self.config.scenarios,
                    moment,
                )?;
                (episode, Some(moment.id()))
            }
            None => (self.start_episode(stage, level, seed)?, None),
        };
        self.play_moment = play_moment;
        self.view = episode.controller_view();
        let observation = self.view.1;
        self.episode = Some(episode);
        self.stage = stage;
        self.level = level;
        self.previous_throttles = [0.0; NOZZLE_COUNT];
        self.flying_s = 0.0;
        self.control_steps = 0;
        Ok(observation)
    }

    /// One control step with the policy's `action` (each in −1..1, SPEC §9.3). Returns
    /// None before the first `reset` or after the episode ended (call `reset` again).
    pub fn step(&mut self, action: [f32; NOZZLE_COUNT]) -> Option<StepOutcome> {
        self.step_throttles(throttles_from_action(action))
    }

    /// The running episode's world, e.g. to place another engine's car where it starts.
    pub fn world(&self) -> Option<&World> {
        self.episode.as_ref().map(Episode::world)
    }

    /// The running episode's drawn car and world.
    pub fn variation(&self) -> Option<&EpisodeVariation> {
        self.episode.as_ref().map(Episode::variation)
    }

    /// The noisy car state and the observation a controller saw at the latest `reset`
    /// or `step` (the observation is the one that call returned).
    pub fn controller_view(&self) -> (CarState, Observation) {
        self.view
    }

    /// The thrusters' state for the actuator-aware allocation, as eval reads it
    /// (`Episode::actuator_state`): None with no running episode or under latency.
    pub fn actuator_state(&self) -> Option<ActuatorState> {
        self.episode.as_ref().and_then(Episode::actuator_state)
    }

    /// The landing summary eval's controllers see (`Episode::landing_view`): None with no
    /// running episode or on the ground.
    pub fn landing_view(&self) -> Option<LandingView> {
        self.episode.as_ref().and_then(Episode::landing_view)
    }

    /// One control step with `throttles` (each in 0..1) given directly, e.g. PD's
    /// throttles plus a policy's residual. Returns None like `step`.
    pub fn step_throttles(&mut self, throttles: [f32; NOZZLE_COUNT]) -> Option<StepOutcome> {
        let start = self.begin_control_step()?;
        loop {
            self.episode.as_mut()?.step(throttles);
            if self.after_physics_step() {
                break;
            }
        }
        self.finish_control_step(start, throttles)
    }

    /// The first part of a control step: None with no running episode. Then run physics
    /// steps (for a car another engine moves, `begin_external_step` and
    /// `finish_external_step`) until one reports the control step done, and close it with
    /// `finish_control_step`.
    pub fn begin_control_step(&self) -> Option<ControlStart> {
        let episode = self.episode.as_ref()?;
        (episode.status() == EpisodeStatus::Running).then(|| ControlStart {
            saves: episode.saves(),
            hard_landings: episode.hard_landings(),
            air_used_kg: episode.world().air_used_kg(),
        })
    }

    /// The stage and curriculum level of the episode in progress (before the first reset,
    /// the ones it was made with).
    pub fn stage_and_level(&self) -> (Stage, u32) {
        (self.stage, self.level)
    }

    /// The running episode, for an engine that moves its car; None before a reset.
    pub fn episode(&self) -> Option<&Episode> {
        self.episode.as_ref()
    }

    /// `Episode::hold_buttons` on the running episode.
    pub fn hold_buttons(&mut self, held: HeldButtons) {
        if let Some(episode) = self.episode.as_mut() {
            episode.hold_buttons(held);
        }
    }

    /// `Episode::begin_external_step` with the controller's `throttles`.
    pub fn begin_external_step(
        &mut self,
        throttles: [f32; NOZZLE_COUNT],
    ) -> Option<PhysicsCommand> {
        self.episode.as_mut()?.begin_external_step(throttles)
    }

    /// Takes the state the other engine reached. True once the control step is done.
    pub fn finish_external_step(&mut self, sample: &PhysicsSample) -> bool {
        if let Some(episode) = self.episode.as_mut() {
            episode.finish_external_step(sample);
        }
        self.after_physics_step()
    }

    /// Counts flight time, and says whether this physics step ended the control step
    /// (SPEC §7.1: two of them, or fewer if the episode ends).
    fn after_physics_step(&mut self) -> bool {
        let Some(episode) = self.episode.as_ref() else {
            return true;
        };
        // How long nothing (wheels, body or roof) has touched anything.
        if episode.anything_touching() {
            self.flying_s = 0.0;
        } else {
            self.flying_s += PHYSICS_DT_S;
        }
        episode.status() != EpisodeStatus::Running || episode.world().is_control_step()
    }

    /// The outcome of the control step that began with `start`, flown with `throttles`.
    pub fn finish_control_step(
        &mut self,
        start: ControlStart,
        throttles: [f32; NOZZLE_COUNT],
    ) -> Option<StepOutcome> {
        let mut episode = self.episode.take()?;
        self.control_steps += 1;
        let status = episode.status();
        let crashed = matches!(status, EpisodeStatus::Crashed(_));
        let step_events = StepEvents {
            saved: episode.saves() > start.saves,
            crashed,
            succeeded: status == EpisodeStatus::Succeeded,
            hard_landings: episode.hard_landings() - start.hard_landings,
        };
        let air_used_kg = episode.world().air_used_kg() - start.air_used_kg;
        let summary = self.summarise(&episode, throttles, air_used_kg, step_events);
        self.previous_throttles = throttles;
        self.view = episode.controller_view();
        let outcome = StepOutcome {
            observation: self.view.1,
            terms: reward_terms(&summary, &self.config.reward),
            terminated: crashed
                || matches!(
                    status,
                    EpisodeStatus::Succeeded
                        | EpisodeStatus::HitObstacle
                        | EpisodeStatus::BadLanding
                ),
            truncated: status == EpisodeStatus::TimedOut,
            finished: self.finished(&episode, status),
        };
        self.episode = Some(episode);
        Some(outcome)
    }

    /// A new episode of `stage` at `level` from `seed`, with a randomized car and world
    /// (SPEC §9.8) when `randomize` is on, and the scenarios' outside forces.
    fn start_episode(&self, stage: Stage, level: u32, seed: u64) -> Result<Episode, PlaceCarError> {
        let config = &self.config;
        let scenarios = config.scenarios.at_level(stage, level);
        let randomized = randomizes_episode(config.randomize, config.randomize_share, seed);
        let randomization = randomized.then_some(&scenarios.randomization);
        let variation =
            EpisodeVariation::for_seed(randomization, &config.vehicle, config.mode, seed);
        if stage == Stage::G {
            let scenario = generate_scenario(&variation, &scenarios, seed)?;
            let verdict = judge_scenario(&scenario, &config.vehicle, config.mode);
            if verdict == ScenarioVerdict::Impossible {
                return Err(PlaceCarError::ImpossibleScenario { seed });
            }
            return Episode::from_scenario(&config.vehicle, config.mode, &scenarios, &scenario);
        }
        let mut episode = Episode::start(&variation, &scenarios, stage, seed)?;
        episode.add_outside_forces(&scenarios);
        Ok(episode)
    }

    /// The numbers the reward needs for this control step.
    fn summarise(
        &self,
        episode: &Episode,
        throttles: [f32; NOZZLE_COUNT],
        air_used_kg: f32,
        events: StepEvents,
    ) -> StepSummary {
        let state = episode.car_state();
        let mode = episode.world().mode();
        // Only read when `saved`, and then the save just set them (SPEC §9.4).
        let landing = episode.last_save_landing().unwrap_or(Touchdown::of(&state));
        let quality = episode.last_save_quality().unwrap_or_default();
        StepSummary {
            up_alignment: state.up_alignment(),
            spin_rad_s: state.spin_rad_s(),
            landing_spin_rad_s: landing.spin_rad_s,
            landing_fall_m_s: landing.fall_m_s,
            landing_heading_error_rad: quality.heading_error_rad,
            landing_speed_kept: quality.speed_kept,
            air_used_kg,
            tank_capacity_kg: mode.tank_capacity_kg,
            unlimited_air: mode.unlimited_air,
            throttles,
            previous_throttles: self.previous_throttles,
            airborne_s: self.flying_s,
            saved: events.saved,
            crashed: events.crashed,
            hard_landings: events.hard_landings,
            unsettled: episode.unsettled_after_touchdown(),
            succeeded: events.succeeded,
            air_left_fraction: episode.world().air_fraction(),
            g_load: episode.world().g_load(),
        }
    }

    /// The finished-episode row, if the episode just ended.
    fn finished(&self, episode: &Episode, status: EpisodeStatus) -> Option<FinishedEpisode> {
        if status == EpisodeStatus::Running {
            return None;
        }
        Some(FinishedEpisode {
            result: episode.result(),
            stage: self.stage,
            level: self.level,
            control_steps: self.control_steps,
            play_moment: self.play_moment.clone(),
        })
    }
}

/// Whether the training episode with `seed` runs on a randomized car and world: with
/// `randomize` on, a `randomize_share` of episodes, picked from the seed alone.
pub fn randomizes_episode(randomize: bool, randomize_share: f32, seed: u64) -> bool {
    if !randomize {
        return false;
    }
    let mut rng = stream_rng(seed, RANDOMIZE_PICK_RNG_STREAM);
    rng.random::<f32>() < randomize_share
}

#[cfg(test)]
#[path = "external_tests.rs"]
mod external_tests;

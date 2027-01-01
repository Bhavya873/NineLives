//! Flying one practice case the way the shipped game would: the Hybrid with a given
//! policy, its PD built from the Realistic settings in every mode, as the game's is.

use std::sync::Arc;

use nl_control::config::DEFAULT_CONTROLLERS_TOML;
use nl_control::moment::{MomentFlight, fly_to_end};
use nl_control::{ControllerChoices, ControllerKind};
use nl_policy::Policy;
use nl_rules::modes::{DEFAULT_MODES_TOML, ModesConfig};
use nl_rules::play_moment::PlayMoment;
use nl_rules::randomization::EpisodeVariation;
use nl_rules::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig, Stage};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};
use nl_sim::episode::Episode;

use crate::PracticeError;

/// Where one case starts.
#[derive(Debug, Clone)]
pub(crate) enum Start {
    /// A play moment (`original`) or a nudged copy of one.
    Moment {
        moment: Box<PlayMoment>,
        original: bool,
    },
    /// An ordinary training start in Realistic mode, from a seed.
    Ordinary(Stage, u64),
}

impl Start {
    /// True for a moment as the player had it, not a nudged copy.
    pub(crate) fn is_original(&self) -> bool {
        matches!(self, Start::Moment { original: true, .. })
    }
}

/// The car, the rules and the controller settings every case is flown with.
pub(crate) struct Pilot {
    vehicle: VehicleConfig,
    modes: ModesConfig,
    scenarios: ScenariosConfig,
    choices: ControllerChoices,
}

impl Pilot {
    /// A pilot with the repo's configs, built in.
    pub(crate) fn new() -> Result<Pilot, PracticeError> {
        let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML)
            .map_err(|error| PracticeError::Config(error.to_string()))?;
        let modes = ModesConfig::from_toml_str(DEFAULT_MODES_TOML)
            .map_err(|error| PracticeError::Config(error.to_string()))?;
        let scenarios = ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML)
            .map_err(|error| PracticeError::Config(error.to_string()))?;
        let choices = ControllerChoices::from_configs(
            &vehicle,
            modes.realistic,
            DEFAULT_CONTROLLERS_TOML,
            None,
        )
        .map_err(|error| PracticeError::Config(error.to_string()))?;
        Ok(Pilot {
            vehicle,
            modes,
            scenarios,
            choices,
        })
    }

    /// Flies `start` to its end with the Hybrid using `policy`.
    pub(crate) fn fly(
        &mut self,
        start: &Start,
        policy: &Arc<Policy>,
    ) -> Result<MomentFlight, PracticeError> {
        self.choices.policy = Some(Arc::clone(policy));
        let mut hybrid = ControllerKind::from_name("hybrid", &self.choices)
            .map_err(|error| PracticeError::Config(error.to_string()))?;
        let (episode, seed) = match start {
            Start::Moment { moment, .. } => {
                let episode = Episode::start_from_moment(
                    &self.vehicle,
                    &self.modes,
                    &self.scenarios,
                    moment,
                )?;
                (episode, moment.seed())
            }
            Start::Ordinary(stage, seed) => {
                let plain = EpisodeVariation::none(&self.vehicle, self.modes.realistic);
                let episode = Episode::start(&plain, &self.scenarios, *stage, *seed)?;
                (episode, *seed)
            }
        };
        Ok(fly_to_end(episode, seed, &mut hybrid))
    }
}

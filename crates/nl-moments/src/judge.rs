//! Whether a moment is worth keeping: it is flown by the shipped Hybrid
//! (`nl_control::moment`). The flight ends at the episode's time limit at the latest, so
//! no moment can keep the server busy for long.

use nl_control::config::DEFAULT_CONTROLLERS_TOML;
use nl_control::moment::{MomentFlight, fly_moment};
use nl_control::{BuildControllerError, ControllerChoices, ControllerKind};
use nl_rules::checkpoint::PlaceCarError;
use nl_rules::modes::{DEFAULT_MODES_TOML, ModesConfig};
use nl_rules::play_moment::PlayMoment;
use nl_rules::scenarios::{DEFAULT_SCENARIOS_TOML, ScenariosConfig};
use nl_rules::vehicle_config::{DEFAULT_VEHICLE_TOML, VehicleConfig};

/// The released policy, the one the game flies.
const POLICY_JSON: &str = include_str!("../../../models/policy.json");

/// The car, the rules and the controllers, loaded once.
pub struct Judge {
    vehicle: VehicleConfig,
    modes: ModesConfig,
    scenarios: ScenariosConfig,
    choices: ControllerChoices,
}

/// Why a judge could not be built or a moment could not be flown.
#[derive(Debug, thiserror::Error)]
pub enum JudgeError {
    /// A built-in config is broken.
    #[error("built-in config: {0}")]
    Config(String),
    /// The built-in policy or controller settings are broken.
    #[error(transparent)]
    Controller(#[from] BuildControllerError),
    /// The sim could not place the car as the moment says.
    #[error(transparent)]
    Place(#[from] PlaceCarError),
}

impl Judge {
    /// The repo's car, rules and released policy, as built into this program.
    pub fn built_in() -> Result<Judge, JudgeError> {
        let config = |error: &dyn std::fmt::Display| JudgeError::Config(error.to_string());
        let vehicle = VehicleConfig::from_toml_str(DEFAULT_VEHICLE_TOML).map_err(|e| config(&e))?;
        let modes = ModesConfig::from_toml_str(DEFAULT_MODES_TOML).map_err(|e| config(&e))?;
        let scenarios =
            ScenariosConfig::from_toml_str(DEFAULT_SCENARIOS_TOML).map_err(|e| config(&e))?;
        let choices =
            ControllerChoices::from_configs(&vehicle, DEFAULT_CONTROLLERS_TOML, Some(POLICY_JSON))?;
        Ok(Judge {
            choices,
            vehicle,
            modes,
            scenarios,
        })
    }

    /// Flies `moment` to its end. This takes CPU time: keep it off the async threads.
    pub fn fly(&self, moment: &PlayMoment) -> Result<MomentFlight, JudgeError> {
        let mut hybrid = ControllerKind::from_name("hybrid", &self.choices)
            .map_err(BuildControllerError::from)?;
        Ok(fly_moment(
            &self.vehicle,
            &self.modes,
            &self.scenarios,
            moment,
            &mut hybrid,
        )?)
    }
}

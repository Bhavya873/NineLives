//! The JSON that configures a `BatchedSim`: the text of each TOML config plus the mode
//! and stage to run. Python reads the files (`ninelives.sim_config`) and passes their
//! text, so the Rust module never touches the file system.

use nl_control::ResidualSettings;
use nl_rules::modes::ModesConfig;
use nl_rules::randomization::CarChange;
use nl_rules::reward::RewardConfig;
use nl_rules::scenarios::{ScenariosConfig, Stage};
use nl_rules::vehicle_config::VehicleConfig;
use nl_sim::training::TrainingConfig;
use serde::Deserialize;

/// The fields of the config JSON. Those without a serde default are required.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct SimConfigJson {
    vehicle_toml: String,
    modes_toml: String,
    scenarios_toml: String,
    reward_toml: String,
    /// "realistic" or "arcade".
    mode: String,
    /// "A" to "G".
    stage: String,
    /// configs/controllers.toml (PD's gains, for `run_eval`).
    controllers_toml: String,
    /// Domain randomization (SPEC §9.8) for `BatchedSim` episodes and, with `eval --dr`,
    /// for `run_eval`.
    randomize: bool,
    /// With `randomize`, also draw the mode each episode; false keeps `mode`'s preset,
    /// for a policy trained for one mode. Without it, true.
    #[serde(default = "always")]
    randomize_mode: bool,
    /// With `randomize`, the share of `BatchedSim` episodes randomized (0..=1); the rest
    /// run on the plain car and world. Without it, 1: every episode.
    #[serde(default = "every_episode")]
    randomize_share: f32,
    /// configs/pieces.json (Stage D's course pieces); without it the built-in copy.
    #[serde(default)]
    pieces_json: Option<String>,
    /// Residual control for `BatchedSim` (M7 approach 2); without it the action is the
    /// throttle as usual.
    #[serde(default)]
    residual: Option<ResidualJson>,
    /// "hybrid": `BatchedSim` trains under the game's Hybrid gate (PD flies until the gate
    /// hands over; each AI stretch is one episode). Without it, the policy flies always.
    #[serde(default)]
    controller: Option<String>,
    /// One fixed change to the plain car, for a MuJoCo eval (`ninelives.robustness_sweep`),
    /// e.g. `{"mass_factor": 1.2}`. Not with `randomize`.
    #[serde(default)]
    change: Option<CarChange>,
    /// configs/obstacles.toml (stage G's catalogue); without it the built-in copy.
    #[serde(default)]
    obstacles_toml: Option<String>,
    /// The car's name, which a saved scenario states. Without it, "current".
    #[serde(default = "current_car")]
    car: String,
}

/// Serde default for `car`.
fn current_car() -> String {
    "current".to_string()
}

/// Serde default for `randomize_mode`.
fn always() -> bool {
    true
}

/// Serde default for `randomize_share`.
fn every_episode() -> f32 {
    1.0
}

/// `residual` in the config JSON: which controller the policy's action is added to and
/// how much throttle one unit of action is worth.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ResidualJson {
    /// Only "pd" so far.
    base: String,
    /// Throttle per unit of action (above 0).
    scale: f32,
    /// Divide the nudge by the mode's thrust scale (default off: the first residual run).
    #[serde(default)]
    force_scaled: bool,
    /// The policy's 11th action gates every nudge (default off).
    #[serde(default)]
    gated: bool,
}

/// A parsed config: what to build each environment from, and which stage it starts in.
pub struct SimConfig {
    /// The car, mode, scenarios and reward every environment is built from.
    pub training: TrainingConfig,
    /// Both presets of modes.toml, for play moments (each replays in its own mode).
    pub modes: ModesConfig,
    /// The stage every environment starts in.
    pub stage: Stage,
    /// The text of controllers.toml (for PD in `run_eval` and residual control).
    pub controllers_toml: String,
    /// Residual control: each env's throttles are PD's plus the action, applied per these
    /// settings. None: the action alone sets the throttles.
    pub residual: Option<ResidualSettings>,
    /// Train under the Hybrid gate (config `"controller": "hybrid"`).
    pub hybrid: bool,
    /// One fixed change to the plain car; only `MujocoEval` applies it.
    pub change: Option<CarChange>,
    /// The car's and the mode's names, as a saved scenario states them.
    pub car: String,
    pub mode_name: String,
}

impl SimConfig {
    /// For the runners on Rapier: refuses outside forces and the pressure air model
    /// instead of flying without them.
    pub fn refuse_mujoco_only(&self) -> Result<(), String> {
        if self.training.scenarios.active_outside_forces().is_some() {
            return Err("sim config JSON: outside forces work only on MuJoCo (set \
                 outside_forces.strength to 0, or use simulator \"mujoco\")"
                .to_string());
        }
        if self.training.mode.pressure_air.is_some() {
            return Err(
                "sim config JSON: the pressure air model works only on MuJoCo (take \
                 out [pressure_air], or use simulator \"mujoco\")"
                    .to_string(),
            );
        }
        Ok(())
    }

    /// For the runners that cannot apply a `change`: refuses it instead of ignoring it.
    pub fn refuse_change(&self) -> Result<(), String> {
        match self.change {
            Some(_) => Err("sim config JSON: change works only for a MuJoCo eval".to_string()),
            None => Ok(()),
        }
    }
}

/// Parses the config JSON. The error says which part is wrong.
pub fn parse_sim_config(json: &str) -> Result<SimConfig, String> {
    let fields: SimConfigJson =
        serde_json::from_str(json).map_err(|error| format!("sim config JSON: {error}"))?;
    let vehicle = VehicleConfig::from_toml_str(&fields.vehicle_toml).map_err(as_message)?;
    let modes = ModesConfig::from_toml_str(&fields.modes_toml).map_err(as_message)?;
    let scenarios = parse_scenarios(&fields)?;
    let reward = RewardConfig::from_toml_str(&fields.reward_toml).map_err(as_message)?;
    let mode = modes.by_name(&fields.mode).ok_or_else(|| {
        format!(
            "sim config JSON: mode must be \"realistic\" or \"arcade\", not {:?}",
            fields.mode
        )
    })?;
    let stage = parse_stage(&fields.stage)?;
    let residual = match &fields.residual {
        None => None,
        Some(residual) => Some(parse_residual(residual)?),
    };
    let hybrid = parse_hybrid(fields.controller.as_deref(), residual.is_some())?;
    check_randomize_share(fields.randomize_share)?;
    if fields.change.is_some() && fields.randomize {
        return Err("sim config JSON: change cannot be used with randomize".to_string());
    }
    Ok(SimConfig {
        training: TrainingConfig {
            vehicle,
            mode,
            scenarios,
            reward,
            randomize: fields.randomize,
            randomize_share: fields.randomize_share,
        },
        modes,
        stage,
        controllers_toml: fields.controllers_toml,
        residual,
        hybrid,
        change: fields.change,
        car: fields.car,
        mode_name: fields.mode,
    })
}

/// The scenarios config, with the course pieces and the mode randomization from `fields`.
fn parse_scenarios(fields: &SimConfigJson) -> Result<ScenariosConfig, String> {
    let mut scenarios =
        ScenariosConfig::from_toml_str(&fields.scenarios_toml).map_err(as_message)?;
    if let Some(pieces_json) = &fields.pieces_json {
        scenarios = scenarios
            .with_pieces_json(pieces_json)
            .map_err(as_message)?;
    }
    if let Some(obstacles_toml) = &fields.obstacles_toml {
        scenarios = scenarios.with_obstacles_toml(obstacles_toml)?;
    }
    scenarios.randomization.vary_mode = fields.randomize_mode;
    Ok(scenarios)
}

/// Checks the share of randomized episodes is between 0 and 1.
fn check_randomize_share(randomize_share: f32) -> Result<(), String> {
    if !(0.0..=1.0).contains(&randomize_share) {
        return Err(format!(
            "sim config JSON: randomize_share must be between 0 and 1, not {randomize_share}"
        ));
    }
    Ok(())
}

/// The residual settings, after checking the base controller is PD (`ResidualPd::new`
/// checks the scale).
fn parse_residual(residual: &ResidualJson) -> Result<ResidualSettings, String> {
    if residual.base != "pd" {
        return Err(format!(
            "sim config JSON: residual.base must be \"pd\", not {:?}",
            residual.base
        ));
    }
    Ok(ResidualSettings {
        scale: residual.scale,
        force_scaled: residual.force_scaled,
        gated: residual.gated,
    })
}

/// True for `"controller": "hybrid"`; refuses any other name, and Hybrid gating together
/// with residual control (the gate hands the policy the whole car, not a nudge).
fn parse_hybrid(controller: Option<&str>, with_residual: bool) -> Result<bool, String> {
    match controller {
        None => Ok(false),
        Some("hybrid") if with_residual => {
            Err("sim config JSON: \"controller\": \"hybrid\" cannot be used with residual".into())
        }
        Some("hybrid") => Ok(true),
        Some(other) => Err(format!(
            "sim config JSON: controller must be \"hybrid\" (or left out), not {other:?}"
        )),
    }
}

/// A config error as the message Python shows (each names its file and field).
fn as_message(error: impl std::fmt::Display) -> String {
    error.to_string()
}

/// Refuses stage G on a runner that moves its cars with Rapier.
pub fn refuse_scenario_stage(stage: Stage) -> Result<(), String> {
    match stage {
        Stage::G => Err("stage G runs only on MuJoCo (use simulator \"mujoco\")".to_string()),
        _ => Ok(()),
    }
}

/// "A" to "G" as a `Stage`, or an error that lists the valid names.
pub fn parse_stage(name: &str) -> Result<Stage, String> {
    Stage::from_name(name)
        .ok_or_else(|| format!("stage must be one of \"A\" to \"G\", not {name:?}"))
}

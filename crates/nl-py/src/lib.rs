//! The `ninelives_sim` Python module (SPEC §9.1): `BatchedSim` for training, `run_eval`
//! and `policy_actions` for evaluation and export checks, `read_play_moments` and
//! `fly_play_moments` for shared play moments, `take_rows` for the update's minibatches,
//! `PdController` to fly a car from another simulator, `MujocoEpisodes` and `MujocoEval` to
//! run the rules on a batch of MuJoCo cars, `scenario_verdicts` and `SaveLimit` for the
//! physical limit, plus the observation layout and its
//! schema hash, so Python never re-declares them (CONTRIBUTING.md golden rules 1, 4).

mod batched_sim;
mod config;
mod env_slot;
mod eval;
mod hybrid_pd;
mod mujoco_episodes;
mod pd;
mod play;
mod rows;
mod save_limit;
mod situations;

use nl_rules::conventions;
use nl_rules::obs::{OBS_SPEC, obs_schema_hash};
use nl_rules::reward::RewardTerms;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

use crate::batched_sim::BatchedSim;
use crate::eval::{driving_air_kg, policy_actions, run_eval};
use crate::mujoco_episodes::{
    MujocoEpisodes, MujocoEval, check_scenario, mujoco_car_fields, mujoco_command_fields,
    mujoco_control_fields, mujoco_row_fields, scenario_verdicts,
};
use crate::pd::PdController;
use crate::play::{fly_play_moments, read_play_moments};
use crate::rows::take_rows;
use crate::save_limit::SaveLimit;
use crate::situations::{SITUATION_NAMES, THROTTLE_AT_LIMIT};

/// The nozzle names in their fixed index order.
#[pyfunction]
fn nozzle_names() -> Vec<&'static str> {
    conventions::NOZZLE_NAMES.to_vec()
}

/// The eight rare situations an eval on MuJoCo counts, by name.
#[pyfunction]
fn situation_names() -> Vec<&'static str> {
    SITUATION_NAMES.to_vec()
}

/// A valve told to open at least this far is at its limit.
#[pyfunction]
fn throttle_at_limit() -> f32 {
    THROTTLE_AT_LIMIT
}

/// A contact point this close to a surface, or closer, counts as touching, in m.
#[pyfunction]
fn touch_distance_m() -> f32 {
    nl_rules::contacts::TOUCH_DISTANCE_M
}

/// The physics step length, in seconds.
#[pyfunction]
fn physics_dt_s() -> f32 {
    conventions::PHYSICS_DT_S
}

/// The observation layout (SPEC §9.2): one dict per value with its `name`, `index`,
/// `low` and `high`, in order.
#[pyfunction(name = "obs_spec")]
fn obs_spec_py(py: Python<'_>) -> PyResult<Vec<Bound<'_, PyDict>>> {
    let mut fields = Vec::with_capacity(OBS_SPEC.len());
    for (index, field) in OBS_SPEC.iter().enumerate() {
        let entry = PyDict::new(py);
        entry.set_item("name", field.name)?;
        entry.set_item("index", index)?;
        entry.set_item("low", field.low)?;
        entry.set_item("high", field.high)?;
        fields.push(entry);
    }
    Ok(fields)
}

/// The observation schema hash (16 hex digits); policies must carry the same one.
#[pyfunction(name = "obs_schema_hash")]
fn obs_schema_hash_py() -> String {
    obs_schema_hash()
}

/// A fingerprint (16 hex digits) of the given texts, in order; the same one the Rust eval
/// runner writes into its artifacts (`nl_rules::provenance::text_hash`).
#[pyfunction]
fn text_hash(parts: Vec<String>) -> String {
    let parts: Vec<&str> = parts.iter().map(String::as_str).collect();
    nl_rules::provenance::text_hash(&parts)
}

/// The fingerprint of the physics settings, from their file texts
/// (`nl_rules::provenance::physics_hash`).
#[pyfunction]
fn physics_hash(
    vehicle_toml: &str,
    modes_toml: &str,
    pieces_json: &str,
    approach_toml: &str,
) -> String {
    nl_rules::provenance::physics_hash(vehicle_toml, modes_toml, pieces_json, approach_toml)
}

/// Checks the whole text of a saved scenario file and returns its car, mode, seed and the
/// fingerprint of the obstacle settings it was drawn with.
#[pyfunction]
fn scenario_header(text: &str) -> PyResult<(String, String, u64, String)> {
    let file = nl_rules::scenario::ScenarioFile::from_json_str(text)
        .map_err(|error| PyValueError::new_err(error.to_string()))?;
    let scenario = file.scenario;
    Ok((file.car, file.mode, scenario.seed, scenario.settings_hash))
}

/// The `format` and `version` an exported policy file must carry (SPEC §9.12).
#[pyfunction]
fn policy_format() -> (&'static str, u32) {
    (nl_policy::POLICY_FORMAT, nl_policy::POLICY_FORMAT_VERSION)
}

/// The names of `info["reward_terms"]` columns, in order.
#[pyfunction]
fn reward_term_names() -> Vec<&'static str> {
    RewardTerms::NAMES.to_vec()
}

/// The Python module definition. The function name must match the module name.
#[pymodule]
fn ninelives_sim(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<BatchedSim>()?;
    module.add_class::<PdController>()?;
    module.add_class::<MujocoEpisodes>()?;
    module.add_class::<MujocoEval>()?;
    module.add_class::<SaveLimit>()?;
    module.add_function(wrap_pyfunction!(scenario_verdicts, module)?)?;
    module.add_function(wrap_pyfunction!(check_scenario, module)?)?;
    module.add_function(wrap_pyfunction!(mujoco_car_fields, module)?)?;
    module.add_function(wrap_pyfunction!(mujoco_command_fields, module)?)?;
    module.add_function(wrap_pyfunction!(mujoco_row_fields, module)?)?;
    module.add_function(wrap_pyfunction!(mujoco_control_fields, module)?)?;
    module.add_function(wrap_pyfunction!(run_eval, module)?)?;
    module.add_function(wrap_pyfunction!(read_play_moments, module)?)?;
    module.add_function(wrap_pyfunction!(fly_play_moments, module)?)?;
    module.add_function(wrap_pyfunction!(take_rows, module)?)?;
    module.add_function(wrap_pyfunction!(driving_air_kg, module)?)?;
    module.add_function(wrap_pyfunction!(policy_actions, module)?)?;
    module.add_function(wrap_pyfunction!(policy_format, module)?)?;
    module.add_function(wrap_pyfunction!(nozzle_names, module)?)?;
    module.add_function(wrap_pyfunction!(physics_dt_s, module)?)?;
    module.add_function(wrap_pyfunction!(situation_names, module)?)?;
    module.add_function(wrap_pyfunction!(throttle_at_limit, module)?)?;
    module.add_function(wrap_pyfunction!(touch_distance_m, module)?)?;
    module.add_function(wrap_pyfunction!(obs_spec_py, module)?)?;
    module.add_function(wrap_pyfunction!(obs_schema_hash_py, module)?)?;
    module.add_function(wrap_pyfunction!(reward_term_names, module)?)?;
    module.add_function(wrap_pyfunction!(text_hash, module)?)?;
    module.add_function(wrap_pyfunction!(physics_hash, module)?)?;
    module.add_function(wrap_pyfunction!(scenario_header, module)?)?;
    Ok(())
}

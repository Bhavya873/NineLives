//! Play moments for Python (docs/contracts/play-moments.md): `read_play_moments` checks a
//! JSON Lines text and gives each moment's id, and `fly_play_moments` replays moments with
//! a controller for the `play` eval cell. Both call the Rust type and replay.

use nl_control::build_controller;
use nl_control::moment::{MomentFlight, fly_moment};
use nl_rules::play_moment::{MomentMode, PlayMoment};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use rayon::prelude::*;

use crate::config::{SimConfig, parse_sim_config};

/// Every moment of `moments_jsonl` (one per line) as `(id, canonical JSON)`, in order.
/// Raises ValueError naming the first bad line.
#[pyfunction]
pub fn read_play_moments(moments_jsonl: &str) -> PyResult<Vec<(String, String)>> {
    let moments = parse_moments(moments_jsonl)?;
    Ok(moments
        .iter()
        .map(|moment| (moment.id(), moment.to_json()))
        .collect())
}

/// Replays each moment of `moments_jsonl` with `controller`, built as the game builds it
/// for the moment's mode (the config's own mode is not used). Returns `(id, landed,
/// ai_had_nozzles)` per moment, in order.
#[pyfunction]
#[pyo3(signature = (controller, config_json, moments_jsonl, policy_json=None))]
pub fn fly_play_moments(
    py: Python<'_>,
    controller: &str,
    config_json: &str,
    moments_jsonl: &str,
    policy_json: Option<&str>,
) -> PyResult<Vec<(String, bool, bool)>> {
    let config = parse_sim_config(config_json).map_err(PyValueError::new_err)?;
    config.refuse_change().map_err(PyValueError::new_err)?;
    config
        .refuse_outside_forces()
        .map_err(PyValueError::new_err)?;
    let moments = parse_moments(moments_jsonl)?;
    let build = |mode| {
        build_controller(
            controller,
            &config.training.vehicle,
            mode,
            &config.controllers_toml,
            policy_json,
        )
        .map_err(|error| PyValueError::new_err(format!("fly_play_moments: {error}")))
    };
    let realistic = build(config.modes.realistic)?;
    let arcade = build(config.modes.arcade)?;
    let flights: Result<Vec<(String, bool, bool)>, String> = py.detach(|| {
        moments
            .par_iter()
            .map_init(
                || (realistic.clone(), arcade.clone()),
                |(realistic, arcade), moment| {
                    let controller = match moment.mode {
                        MomentMode::Realistic => realistic,
                        MomentMode::Arcade => arcade,
                    };
                    let flight = fly(&config, moment, controller)?;
                    Ok((moment.id(), flight.landed, flight.ai_had_nozzles))
                },
            )
            .collect()
    });
    flights.map_err(PyValueError::new_err)
}

fn parse_moments(moments_jsonl: &str) -> PyResult<Vec<PlayMoment>> {
    PlayMoment::from_json_lines(moments_jsonl)
        .map_err(|error| PyValueError::new_err(format!("play moments {error}")))
}

fn fly(
    config: &SimConfig,
    moment: &PlayMoment,
    controller: &mut nl_control::ControllerKind,
) -> Result<MomentFlight, String> {
    let training = &config.training;
    fly_moment(
        &training.vehicle,
        &config.modes,
        &training.scenarios,
        moment,
        controller,
    )
    .map_err(|error| format!("play moment {}: {error}", moment.id()))
}

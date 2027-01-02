//! The physical limit (`nl_rules::save_limit`) for the save planner, which applies it to
//! the state a car flew to.

use nl_rules::save_limit::{AirState, CarLimits};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use crate::config::parse_sim_config;

/// The limit of the plain car of a sim config, in its mode.
#[pyclass(frozen, module = "ninelives_sim")]
pub struct SaveLimit {
    limits: CarLimits,
}

#[pymethods]
impl SaveLimit {
    #[new]
    fn new(config_json: &str) -> PyResult<Self> {
        let config = parse_sim_config(config_json).map_err(PyValueError::new_err)?;
        let limits = CarLimits::of(&config.training.vehicle, &config.training.mode);
        Ok(SaveLimit { limits })
    }

    /// True if no thruster commands can save a car in this state: it spins faster than
    /// any landing allows however it is flown, and the finish `finish_ahead_m` ahead, if
    /// crossing it in the air counts, is out of reach.
    #[pyo3(signature = (
        spin_body_rad_s, height_m, vertical_speed_m_s, air_kg, time_left_s, finish_ahead_m=None
    ))]
    fn rules_out(
        &self,
        spin_body_rad_s: [f64; 3],
        height_m: f64,
        vertical_speed_m_s: f64,
        air_kg: f64,
        time_left_s: f64,
        finish_ahead_m: Option<f64>,
    ) -> PyResult<bool> {
        let [roll, yaw, pitch] = spin_body_rad_s;
        let values = [
            roll,
            yaw,
            pitch,
            height_m,
            vertical_speed_m_s,
            air_kg,
            time_left_s,
            finish_ahead_m.unwrap_or_default(),
        ];
        if !values.iter().all(|value| value.is_finite()) || air_kg < 0.0 || time_left_s < 0.0 {
            return Err(PyValueError::new_err(format!(
                "save limit: the state must be finite with air and time of zero or more, \
                 not {values:?}"
            )));
        }
        Ok(self.limits.is_impossible(&AirState {
            momentum_n_m_s: self.limits.momentum_n_m_s(spin_body_rad_s),
            height_m,
            vertical_speed_m_s,
            air_kg,
            time_left_s,
            finish_ahead_m,
        }))
    }
}

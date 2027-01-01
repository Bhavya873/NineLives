//! `PdController` for Python: the Rust PD baseline (SPEC §8) flying one car whose state
//! comes from outside this sim, e.g. from the MuJoCo simulator (docs/adr/004). It gets no
//! landing view and no valve state, so PD uses its plain allocation.

use nl_control::config::ControllersConfig;
use nl_control::{ControlCtx, Controller, Pd};
use nl_rules::car_state::CarState;
use nl_rules::conventions::{NOZZLE_COUNT, WHEEL_COUNT};
use nl_rules::modes::ModesConfig;
use nl_rules::vehicle_config::VehicleConfig;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// PD for the car in `vehicle_toml`, in "realistic" or "arcade".
#[pyclass]
pub struct PdController {
    pd: Pd,
}

#[pymethods]
impl PdController {
    #[new]
    fn new(
        vehicle_toml: &str,
        modes_toml: &str,
        controllers_toml: &str,
        mode: &str,
    ) -> PyResult<PdController> {
        let vehicle = VehicleConfig::from_toml_str(vehicle_toml).map_err(value_error)?;
        let modes = ModesConfig::from_toml_str(modes_toml).map_err(value_error)?;
        let controllers =
            ControllersConfig::from_toml_str(controllers_toml).map_err(value_error)?;
        // PD flies the same in every mode; a mistyped mode is still refused.
        if modes.by_name(mode).is_none() {
            return Err(value_error(format!(
                "mode must be \"realistic\" or \"arcade\", not {mode:?}"
            )));
        }
        Ok(PdController {
            pd: Pd::for_vehicle(&vehicle, &controllers),
        })
    }

    /// The 10 throttles PD wants for this car state, in nozzle order. Vectors are in the
    /// body frame (+X forward, +Y up, +Z right). Call once per control step (60 Hz).
    #[allow(clippy::too_many_arguments)] // One argument per `CarState` field.
    fn throttles(
        &mut self,
        gravity_dir_body: [f32; 3],
        angular_velocity_body_rad_s: [f32; 3],
        linear_velocity_body_m_s: [f32; 3],
        height_m: f32,
        wheel_contact: [bool; WHEEL_COUNT],
        mode_thrust_scale: f32,
        tank_gate: f32,
    ) -> PyResult<[f32; NOZZLE_COUNT]> {
        let numbers = gravity_dir_body
            .iter()
            .chain(&angular_velocity_body_rad_s)
            .chain(&linear_velocity_body_m_s)
            .chain([&height_m, &mode_thrust_scale, &tank_gate]);
        if numbers.into_iter().any(|value| !value.is_finite()) {
            return Err(value_error("every car state number must be finite"));
        }
        let state = CarState {
            gravity_dir_body,
            angular_velocity_body_rad_s,
            linear_velocity_body_m_s,
            height_m,
            wheel_contact,
            mode_thrust_scale,
            tank_gate,
        };
        Ok(self.pd.act(&ControlCtx {
            state,
            ..ControlCtx::default()
        }))
    }
}

fn value_error(error: impl std::fmt::Display) -> PyErr {
    PyValueError::new_err(error.to_string())
}

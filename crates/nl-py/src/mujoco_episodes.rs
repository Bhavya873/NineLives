//! The training and eval rules for a batch of cars that MuJoCo moves (`cpp/`, ADR-004).
//! Nothing here simulates: Python steps the C++ batch with the commands from
//! `begin_physics_step` and hands its rows to `finish_physics_step`, which runs the same
//! `nl-sim` rules as `BatchedSim` (`world::external`). Each placement also says which
//! course solids the car's world holds (`nl_rules::course_solids`).
//!
//! A car MuJoCo broke is not judged on that step: `end_faulted` takes it out of training,
//! where its episode ends with no reward, and out of an eval, where its run is marked a
//! simulator fault.
//!
//! A randomised or changed car is drawn here once (`nl_rules::randomization`) and handed to
//! `cpp/` with its placement, so both sides use the same car. So is each episode's wind:
//! its level, direction and gust seed, which `cpp/` blows with its own generator.

use std::collections::{BTreeMap, BTreeSet};

use nl_control::{Controller, ControllerKind, build_controller};
use nl_rules::car_state::WRENCH_SIZE;
use nl_rules::checkpoint::PlaceCarError;
use nl_rules::conventions::NOZZLE_COUNT;
use nl_rules::conventions::throttles_from_action;
use nl_rules::course::CourseSpec;
use nl_rules::course_solids::{CourseSolids, course_solids};
use nl_rules::external::{
    COMMAND_FIELDS, COMMAND_LEN, PhysicsCommand, PhysicsSample, ROW_FIELDS, ROW_LEN,
};
use nl_rules::input::InputFrame;
use nl_rules::randomization::{CarChange, CarValues, EpisodeVariation};
use nl_rules::scenario::{Scenario, ScenarioFile};
use nl_rules::scenario_gen::generate_scenario;
use nl_rules::scenario_verdict::{ScenarioVerdict, judge_scenario};
use nl_rules::scenarios::{ScenariosConfig, Stage};
use nl_rules::vehicle_config::VehicleConfig;
use nl_sim::control::ctx_for_episode;
use nl_sim::episode::{Episode, EpisodeResult, EpisodeStatus, HeldButtons};
use nl_sim::eval::{EvalSummary, summarise};
use nl_sim::training::{ControlStart, StageChoice};
use numpy::ndarray::Array2;
use numpy::{
    IntoPyArray, PyArray1, PyArray2, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use rayon::prelude::*;
use rayon::{ThreadPool, ThreadPoolBuilder};
use serde::Serialize;

use crate::batched_sim::{StepReturn, observations_array, seeds_for_reset, step_return, table};
use crate::config::{SimConfig, parse_sim_config, parse_stage};
use crate::env_slot::{EnvSlot, NOT_RESET, SlotControl, SlotStep};
use crate::situations::{FlightWatch, RunFacts, SituationCount, summarise_situations};

/// Where a car starts, as `cpp/` places it: position 3, rotation (x, y, z, w) 4, linear
/// velocity 3, angular velocity 3 (world frame), air in kg 1, wheel spin in rad/s 1.
const PLACEMENT_LEN: usize = 15;

/// A start given to `MujocoEval`: position 3, rotation (x, y, z, w) 4, linear velocity 3,
/// angular velocity 3 (world frame), as the first numbers of a placement.
const START_LEN: usize = 13;
/// How far from 1 the length of a given start rotation may be.
const UNIT_TOLERANCE: f32 = 1e-3;

/// The layout of a drawn car's row, which `cpp/` applies to its MuJoCo model: each
/// field's name and width, in order. Vectors are in the body frame; the inertia is roll,
/// yaw, pitch about the centre of mass. Python compares it with `cpp/`'s list.
const CAR_FIELDS: [(&str, usize); 10] = [
    ("mass_kg", 1),
    ("center_of_mass_m", 3),
    ("inertia_kg_m2", 3),
    ("max_force_n", NOZZLE_COUNT),
    ("valve_time_constant_s", 1),
    ("friction_slip", 1),
    ("ground_friction", 1),
    ("thrust_scale", 1),
    ("unlimited_air", 1),
    ("tank_capacity_kg", 1),
];
const CAR_LEN: usize = NOZZLE_COUNT + 13;

/// A car's wind as `cpp/` sets it: mean speed and gust size in m/s, the gusts' time
/// constant in s, and the direction it blows towards in rad.
const WIND_LEN: usize = 4;

/// What `begin_physics_step` returns: the commands (N × `COMMAND_LEN`, laid out as
/// `COMMAND_FIELDS`) and which cars to step (N).
type Commands<'py> = (Bound<'py, PyArray2<f32>>, Bound<'py, PyArray1<bool>>);

/// One car's course for `cpp/`: the car's index, its boxes (centre, half size,
/// rotation x, y, z, w), the corners of each convex hull and its slippery patches (start,
/// yaw in rad, length, width, grip).
type CarCourse = (usize, Vec<[f32; 10]>, Vec<Vec<[f32; 3]>>, Vec<[f32; 7]>);

/// What `placements` returns: which cars start afresh (N), where (N × `PLACEMENT_LEN`),
/// which of them are not the plain car (N), what those are (N × `CAR_LEN`), the solids
/// and patches of the cars whose course has any (the others are on plain flat ground), each
/// car's wind (N × `WIND_LEN`) and the seed of its gusts (N).
type Placements<'py> = (
    Bound<'py, PyArray1<bool>>,
    Bound<'py, PyArray2<f32>>,
    Bound<'py, PyArray1<bool>>,
    Bound<'py, PyArray2<f32>>,
    Vec<CarCourse>,
    Bound<'py, PyArray2<f32>>,
    Bound<'py, PyArray1<u64>>,
);

/// Where an episode's car starts, what it is unless it is the plain car, what solids and
/// patches its course has unless it has none, and its wind.
struct Placement {
    pose: [f32; PLACEMENT_LEN],
    car: Option<[f32; CAR_LEN]>,
    course: Option<CourseSolids>,
    wind: [f32; WIND_LEN],
    seed: u64,
}

#[pyfunction]
pub fn mujoco_car_fields() -> Vec<(&'static str, usize)> {
    CAR_FIELDS.to_vec()
}

/// The layout of the commands `begin_physics_step` returns: each field's name and width.
#[pyfunction]
pub fn mujoco_command_fields() -> Vec<(&'static str, usize)> {
    COMMAND_FIELDS.to_vec()
}

/// The layout of the rows `finish_physics_step` reads: each field's name and width.
#[pyfunction]
pub fn mujoco_row_fields() -> Vec<(&'static str, usize)> {
    ROW_FIELDS.to_vec()
}

/// The layout of a car's control row, which a recording keeps: each field's name and
/// width, in order. `cpp/` declares the same list, and Python compares the two.
const CONTROL_FIELDS: [(&str, usize); 9] = [
    ("commanded_throttles", NOZZLE_COUNT),
    ("ai_in_control", 1),
    ("policy_out_of_envelope", 1),
    ("has_allocation", 1),
    ("requested_wrench", WRENCH_SIZE),
    ("predicted_wrench", WRENCH_SIZE),
    ("saturated", NOZZLE_COUNT),
    ("iterations", 1),
    ("thrusters_locked", 1),
];
const CONTROL_LEN: usize = 2 * NOZZLE_COUNT + 2 * WRENCH_SIZE + 5;

/// The control rows (N × `CONTROL_LEN`) and each car's events as (car, JSON).
type ControlRecords<'py> = (Bound<'py, PyArray2<f32>>, Vec<(usize, String)>);

#[pyfunction]
pub fn mujoco_control_fields() -> Vec<(&'static str, usize)> {
    CONTROL_FIELDS.to_vec()
}

/// What `end_faulted` returns for a training car: the broken episode's seed, stage and
/// level, and the actions it was given (control steps × 10), which fly it again.
type FaultedEpisode<'py> = (u64, String, u32, Bound<'py, PyArray2<f32>>);

/// One training environment and its control step in progress.
struct TrainingCar {
    slot: EnvSlot,
    start: Option<ControlStart>,
    throttles: [f32; NOZZLE_COUNT],
    /// The control step still needs physics steps.
    running: bool,
    /// Where the car starts, when an episode began since the last `placements`.
    placement: Option<Placement>,
    /// The buttons the caller holds, kept across episodes.
    held: HeldButtons,
    /// The episode's actions so far, one per control step.
    actions: Vec<[f32; NOZZLE_COUNT]>,
    /// MuJoCo broke the car on this control step.
    faulted: bool,
}

impl TrainingCar {
    fn record_placement(&mut self, plain: &EpisodeVariation) -> Result<(), String> {
        let episode = self.slot.env_mut().episode().ok_or(NOT_RESET)?;
        self.placement = Some(placement(episode, plain)?);
        self.actions.clear();
        Ok(())
    }
}

/// `BatchedSim`'s environments for cars MuJoCo moves.
#[pyclass(module = "ninelives_sim")]
pub struct MujocoEpisodes {
    cars: Vec<TrainingCar>,
    scenarios: ScenariosConfig,
    /// The car and world without randomization, which `cpp/` already has.
    plain: EpisodeVariation,
    pool: ThreadPool,
}

#[pymethods]
impl MujocoEpisodes {
    /// As `BatchedSim(n_envs, config_json, seed, threads)`, refusing what the MuJoCo
    /// simulator does not have yet.
    #[new]
    fn new(n_envs: usize, config_json: &str, seed: u64, threads: usize) -> PyResult<Self> {
        if n_envs == 0 || threads == 0 {
            return Err(refuse("n_envs and threads must each be at least 1"));
        }
        let mut config = parse_sim_config(config_json).map_err(PyValueError::new_err)?;
        config.refuse_change().map_err(PyValueError::new_err)?;
        keep_trusted_pieces(&mut config)?;
        if config.residual.is_some() || config.hybrid {
            return Err(refuse(
                "residual control and controller \"hybrid\" are not supported in training",
            ));
        }
        let cars = (0..n_envs)
            .map(|index| TrainingCar {
                slot: EnvSlot::new(
                    config.training.clone(),
                    config.stage,
                    seed,
                    index as u64,
                    SlotControl::Direct,
                ),
                start: None,
                throttles: [0.0; NOZZLE_COUNT],
                running: false,
                placement: None,
                held: HeldButtons::default(),
                actions: Vec::new(),
                faulted: false,
            })
            .collect();
        let plain = EpisodeVariation::none(&config.training.vehicle, config.training.mode);
        Ok(MujocoEpisodes {
            cars,
            plain,
            scenarios: config.training.scenarios,
            pool: thread_pool(threads)?,
        })
    }

    /// As `BatchedSim.reset`. Place the cars (`placements`) before stepping.
    #[pyo3(signature = (seeds=None))]
    fn reset<'py>(
        &mut self,
        py: Python<'py>,
        seeds: Option<PyReadonlyArray1<'py, u64>>,
    ) -> PyResult<Bound<'py, PyArray2<f32>>> {
        let seeds = seeds_for_reset("MujocoEpisodes", self.cars.len(), seeds)?;
        let mut observations = Vec::with_capacity(self.cars.len());
        for (car, seed) in self.cars.iter_mut().zip(seeds) {
            car.start = None;
            car.running = false;
            car.faulted = false;
            observations.push(car.slot.reset(seed).map_err(PyValueError::new_err)?);
            car.record_placement(&self.plain)
                .map_err(PyValueError::new_err)?;
        }
        observations_array(py, &observations)
    }

    /// The cars whose episodes began since the last call, where each starts and what it is.
    fn placements<'py>(&mut self, py: Python<'py>) -> PyResult<Placements<'py>> {
        let placements: Vec<_> = self
            .cars
            .iter_mut()
            .map(|car| car.placement.take())
            .collect();
        placements_arrays(py, &placements)
    }

    /// Starts one control step with `actions` (N × 10 in −1..1). Then call
    /// `begin_physics_step` and `finish_physics_step` while `stepping`, and `finish_step`.
    fn start_step(&mut self, actions: PyReadonlyArray2<'_, f32>) -> PyResult<()> {
        let actions = actions.as_array();
        let expected = (self.cars.len(), NOZZLE_COUNT);
        if actions.dim() != expected {
            let problem = format!(
                "actions must have shape {expected:?}, not {:?}",
                actions.dim()
            );
            return Err(refuse(&problem));
        }
        for (car, row) in self.cars.iter_mut().zip(actions.rows()) {
            let mut action = [0.0; NOZZLE_COUNT];
            for (value, given) in action.iter_mut().zip(row) {
                *value = *given;
            }
            car.actions.push(action);
            car.throttles = throttles_from_action(action);
            car.slot.env_mut().hold_buttons(car.held);
            car.start = car.slot.env_mut().begin_control_step();
            if car.start.is_none() {
                return Err(PyValueError::new_err(NOT_RESET));
            }
            car.running = true;
        }
        Ok(())
    }

    /// Sets the (Hop, Boost) buttons each car holds down from the next `start_step` on; a
    /// car keeps them across episodes. A Hop starts when its button goes down.
    fn hold_buttons(&mut self, held: Vec<(bool, bool)>) -> PyResult<()> {
        if held.len() != self.cars.len() {
            return Err(refuse("hold_buttons needs one (hop, boost) pair per car"));
        }
        for (car, (hop, boost)) in self.cars.iter_mut().zip(held) {
            car.held = HeldButtons { hop, boost };
        }
        Ok(())
    }

    /// What the C++ cars apply on their next physics step, and which cars take it: a car
    /// whose episode ended on the first one sits out the second.
    fn begin_physics_step<'py>(&mut self, py: Python<'py>) -> PyResult<Commands<'py>> {
        let commands: Vec<_> = self
            .cars
            .iter_mut()
            .map(|car| {
                car.running
                    .then(|| car.slot.env_mut().begin_external_step(car.throttles))
                    .flatten()
            })
            .collect();
        commands_arrays(py, &commands)
    }

    /// Takes the cars MuJoCo broke out of this control step (before its
    /// `finish_physics_step`). `finish_step` then ends their episodes with no reward and
    /// no episode row. Returns what flies each broken episode again, in `cars`' order.
    fn end_faulted<'py>(
        &mut self,
        py: Python<'py>,
        cars: Vec<usize>,
    ) -> PyResult<Vec<FaultedEpisode<'py>>> {
        cars.into_iter()
            .map(|index| {
                let car = self
                    .cars
                    .get_mut(index)
                    .ok_or_else(|| refuse(&format!("there is no car {index}")))?;
                car.running = false;
                car.faulted = true;
                faulted_episode(py, car)
            })
            .collect()
    }

    /// Applies the rules to the state the C++ cars reached (N × the row layout).
    fn finish_physics_step(
        &mut self,
        py: Python<'_>,
        rows: PyReadonlyArray2<'_, f32>,
    ) -> PyResult<()> {
        let rows = row_slice(&rows, self.cars.len())?;
        let (cars, pool) = (&mut self.cars, &self.pool);
        py.detach(|| {
            pool.install(|| {
                cars.par_iter_mut()
                    .zip(rows.par_chunks_exact(ROW_LEN))
                    .enumerate()
                    .filter(|(_, (car, _))| car.running)
                    .try_for_each(|(index, (car, row))| {
                        let sample = read_row(index, row)?;
                        car.running = !car.slot.env_mut().finish_external_step(&sample);
                        Ok::<(), String>(())
                    })
            })
        })
        .map_err(PyValueError::new_err)
    }

    /// True while a car's control step needs another physics step.
    fn stepping(&self) -> bool {
        self.cars.iter().any(|car| car.running)
    }

    /// Ends the control step: what `BatchedSim.step` returns.
    fn finish_step<'py>(&mut self, py: Python<'py>) -> PyResult<StepReturn<'py>> {
        let (cars, pool, plain) = (&mut self.cars, &self.pool, &self.plain);
        let steps: Result<Vec<SlotStep>, String> = py.detach(|| {
            pool.install(|| {
                cars.par_iter_mut()
                    .map(|car| finish_car_step(car, plain))
                    .collect()
            })
        });
        step_return(py, &steps.map_err(PyValueError::new_err)?)
    }

    /// As `BatchedSim.reseed`.
    fn reseed(&mut self, seed: u64) {
        for (index, car) in self.cars.iter_mut().enumerate() {
            car.slot.reseed(seed, index as u64);
        }
    }

    /// As `BatchedSim.level_count`.
    fn level_count(&self, stage: &str) -> PyResult<u32> {
        let stage = parse_stage(stage).map_err(PyValueError::new_err)?;
        Ok(self.scenarios.level_count(stage))
    }

    /// As `BatchedSim.set_stage_and_level`.
    fn set_stage_and_level(&mut self, stage: &str, level: u32) -> PyResult<()> {
        let stage = parse_stage(stage).map_err(PyValueError::new_err)?;
        for car in &mut self.cars {
            car.slot.set_stage_and_level(stage, level);
        }
        Ok(())
    }

    /// The impossible training seeds passed over since the last call, car by car.
    fn take_rejected_seeds(&mut self) -> Vec<u64> {
        self.cars
            .iter_mut()
            .flat_map(|car| car.slot.env_mut().take_rejected_seeds())
            .collect()
    }

    /// As `BatchedSim.set_stage_mix`.
    fn set_stage_mix(&mut self, mix: Vec<(String, f32, u32)>) -> PyResult<()> {
        let choices = mix
            .into_iter()
            .map(|(name, weight, level)| {
                Ok(StageChoice {
                    stage: parse_stage(&name).map_err(PyValueError::new_err)?,
                    weight,
                    level,
                })
            })
            .collect::<PyResult<Vec<_>>>()?;
        for car in &mut self.cars {
            car.slot
                .set_stage_mix(choices.clone())
                .map_err(|error| refuse(&error))?;
        }
        Ok(())
    }
}

/// One car's `finish_step`.
fn finish_car_step(car: &mut TrainingCar, plain: &EpisodeVariation) -> Result<SlotStep, String> {
    if car.running {
        return Err("MujocoEpisodes: finish_step needs both physics steps first".to_string());
    }
    let start = car.start.take().ok_or(NOT_RESET)?;
    let step = if std::mem::take(&mut car.faulted) {
        car.slot.abandon_episode()?
    } else {
        let outcome = car
            .slot
            .env_mut()
            .finish_control_step(start, car.throttles)
            .ok_or(NOT_RESET)?;
        car.slot.close_step(outcome)?
    };
    if step.terminal_observation.is_some() {
        car.record_placement(plain)?;
    }
    Ok(step)
}

fn faulted_episode<'py>(py: Python<'py>, car: &mut TrainingCar) -> PyResult<FaultedEpisode<'py>> {
    let env = car.slot.env_mut();
    let seed = env.episode().ok_or_else(|| refuse(NOT_RESET))?.seed();
    let (stage, level) = env.stage_and_level();
    let stage = serde_json::to_value(stage).map_err(|error| refuse(&error.to_string()))?;
    let stage = stage
        .as_str()
        .ok_or_else(|| refuse("a stage has no name"))?;
    let actions = table(
        py,
        car.actions.len(),
        NOZZLE_COUNT,
        car.actions.as_flattened().to_vec(),
    )?;
    Ok((seed, stage.to_string(), level, actions))
}

/// Who sets a flight's throttles on each control step.
enum Pilot {
    Controller(ControllerKind),
    /// Throttles fixed in advance, one row per control step; shut past the last one.
    Plan(std::vec::IntoIter<[f32; NOZZLE_COUNT]>),
    /// The caller sets the flight's throttles between steps (`set_controls`).
    Caller,
}

/// One evaluation episode and who flies it.
struct Flight {
    episode: Episode,
    /// Stage G: the scenario the episode started from.
    scenario: Option<Scenario>,
    pilot: Pilot,
    throttles: [f32; NOZZLE_COUNT],
    /// MuJoCo broke the car: its episode stops where it was.
    faulted: bool,
    /// What the run met along the way.
    watch: FlightWatch,
}

impl Flight {
    fn running(&self) -> bool {
        !self.faulted && self.episode.status() == EpisodeStatus::Running
    }
}

/// One episode's row of an eval report on MuJoCo.
#[derive(Serialize)]
struct EvalRow {
    #[serde(flatten)]
    result: EpisodeResult,
    /// The run ended because MuJoCo broke the car: neither a success nor a crash. Left
    /// out of every other row's JSON.
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    simulator_fault: bool,
}

/// The summary of an eval report on MuJoCo. Faulted episodes count in its `episodes`.
#[derive(Serialize)]
struct MujocoSummary {
    #[serde(flatten)]
    summary: EvalSummary,
    simulator_faults: usize,
    situations: BTreeMap<&'static str, SituationCount>,
}

/// `run_eval` for cars MuJoCo moves: one car per seed, flown to the end of its episode by
/// the same controllers on the same `ControlCtx`, or by throttles planned in advance.
#[pyclass(module = "ninelives_sim")]
pub struct MujocoEval {
    flights: Vec<Flight>,
    plain: EpisodeVariation,
    /// Stage G: the impossible seeds that fly no car; None on other stages.
    rejected_seeds: Option<Vec<u64>>,
    /// What a saved scenario states.
    car: String,
    mode_name: String,
}

#[pymethods]
impl MujocoEval {
    /// As `run_eval`, but a stage G seed that is impossible flies no car and is listed in
    /// the report's `rejected_seeds`. With `course_json` (SPEC §7.11), every episode runs on that course
    /// instead of its stage's own. With `boost`, every car holds Boost all the way. With
    /// `starts` (episodes × `START_LEN`), each car starts there instead of at its stage's
    /// draw; only for stages on flat ground, or on `course_json` without a driver.
    #[new]
    #[pyo3(signature = (
        controller, config_json, episodes, first_seed, policy_json=None, course_json=None,
        boost=false, starts=None
    ))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        controller: &str,
        config_json: &str,
        episodes: u64,
        first_seed: u64,
        policy_json: Option<&str>,
        course_json: Option<&str>,
        boost: bool,
        starts: Option<PyReadonlyArray2<'_, f32>>,
    ) -> PyResult<Self> {
        let mut config = parse_sim_config(config_json).map_err(PyValueError::new_err)?;
        keep_trusted_pieces(&mut config)?;
        let course = course_json
            .map(CourseSpec::from_json_str)
            .transpose()
            .map_err(|error| refuse(&format!("course_json: {error}")))?;
        if episodes == 0 || first_seed.checked_add(episodes - 1).is_none() {
            return Err(refuse(
                "episodes must be at least 1 and the seeds must fit in u64",
            ));
        }
        let training = &config.training;
        let prototype = build_controller(
            controller,
            &training.vehicle,
            &config.controllers_toml,
            policy_json,
        )
        .map_err(|error| refuse(&error.to_string()))?;
        let pilots = (first_seed..=first_seed + (episodes - 1)).map(|seed| {
            let mut controller = prototype.clone();
            controller.reset(seed);
            (seed, Pilot::Controller(controller))
        });
        let mut eval = MujocoEval::flying(&config, course.as_ref(), boost, pilots)?;
        if eval.flights.is_empty() {
            return Err(refuse(&format!(
                "every seed from {first_seed} to {} is impossible, so there is nothing to \
                 fly (obstacles.toml)",
                first_seed + (episodes - 1)
            )));
        }
        if let Some(starts) = starts {
            place_starts(&mut eval.flights, &starts, course.is_some())?;
        }
        Ok(eval)
    }

    /// One car per entry of `seeds` (a seed may repeat), each flying its own table of
    /// `throttles` (cars × control steps × 10, each 0..1) instead of a controller. Past
    /// the table's last row the throttles are 0. The episodes and their rules are those
    /// of a controller's eval, and an impossible seed is refused.
    #[staticmethod]
    fn from_plans(
        config_json: &str,
        seeds: PyReadonlyArray1<'_, u64>,
        throttles: PyReadonlyArray3<'_, f32>,
    ) -> PyResult<Self> {
        let mut config = parse_sim_config(config_json).map_err(PyValueError::new_err)?;
        keep_trusted_pieces(&mut config)?;
        let seeds = seeds.as_array();
        let throttles = throttles.as_array();
        let (cars, steps, nozzles) = throttles.dim();
        if seeds.is_empty() || cars != seeds.len() || nozzles != NOZZLE_COUNT {
            return Err(refuse(&format!(
                "throttles must have shape (seeds, control steps, {NOZZLE_COUNT}) with at \
                 least one seed, not ({cars}, {steps}, {nozzles}) for {} seeds",
                seeds.len()
            )));
        }
        if !throttles.iter().all(|value| (0.0..=1.0).contains(value)) {
            return Err(refuse(
                "every planned throttle must be a number from 0 to 1",
            ));
        }
        let pilots = seeds
            .iter()
            .zip(throttles.outer_iter())
            .map(|(&seed, table)| {
                let rows: Vec<[f32; NOZZLE_COUNT]> = table
                    .outer_iter()
                    .map(|row| std::array::from_fn(|nozzle| row[nozzle]))
                    .collect();
                (seed, Pilot::Plan(rows.into_iter()))
            });
        let eval = MujocoEval::flying(&config, None, false, pilots)?;
        if let Some(&seed) = eval.rejected_seeds.iter().flatten().next() {
            return Err(refuse(
                &PlaceCarError::ImpossibleScenario { seed }.to_string(),
            ));
        }
        Ok(eval)
    }

    /// One car per (name, scenario file text), each flying its saved scenario with
    /// `controller`; `name` is what errors call the file. The config's stage must be "G",
    /// and its car and mode the files' own.
    #[staticmethod]
    #[pyo3(signature = (controller, config_json, scenarios, policy_json=None, boost=false))]
    fn from_scenarios(
        controller: &str,
        config_json: &str,
        scenarios: Vec<(String, String)>,
        policy_json: Option<&str>,
        boost: bool,
    ) -> PyResult<Self> {
        let config = parse_sim_config(config_json).map_err(PyValueError::new_err)?;
        if config.stage != Stage::G || config.training.randomize || config.change.is_some() {
            return Err(refuse(
                "a saved scenario flies as stage G, and it decides its own car: no \
                 randomize or change",
            ));
        }
        if scenarios.is_empty() {
            return Err(refuse("give at least one scenario"));
        }
        let training = &config.training;
        let prototype = build_controller(
            controller,
            &training.vehicle,
            &config.controllers_toml,
            policy_json,
        )
        .map_err(|error| refuse(&error.to_string()))?;
        let mut seeds = BTreeSet::new();
        let mut flights = Vec::with_capacity(scenarios.len());
        for (name, text) in scenarios {
            let scenario = read_scenario(&config, &text)
                .map_err(|problem| refuse(&format!("{name}: {problem}")))?;
            if !seeds.insert(scenario.seed) {
                return Err(refuse(&format!(
                    "{name}: seed {} is in two scenarios; results are told apart by seed",
                    scenario.seed
                )));
            }
            let mut pilot = prototype.clone();
            pilot.reset(scenario.seed);
            let pilot = Pilot::Controller(pilot);
            let flight = scenario_flight(&config, scenario, pilot, boost)
                .map_err(|problem| refuse(&format!("{name}: {problem}")))?;
            flights.push(flight);
        }
        let plain = EpisodeVariation::none(&training.vehicle, training.mode);
        Ok(MujocoEval {
            flights,
            plain,
            // A saved scenario flies as it is written.
            rejected_seeds: Some(Vec::new()),
            car: config.car,
            mode_name: config.mode_name,
        })
    }

    /// The seed of each car, in car order.
    fn seeds(&self) -> Vec<u64> {
        self.flights
            .iter()
            .map(|flight| flight.episode.seed())
            .collect()
    }

    /// Each stage G car's scenario as its saved file's text; empty for other stages.
    fn scenario_jsons(&self) -> PyResult<Vec<String>> {
        self.flights
            .iter()
            .map(|flight| {
                let Some(scenario) = &flight.scenario else {
                    return Ok(String::new());
                };
                let file = ScenarioFile {
                    car: self.car.clone(),
                    mode: self.mode_name.clone(),
                    scenario: scenario.clone(),
                };
                file.to_json().map_err(|error| refuse(&error.to_string()))
            })
            .collect()
    }

    /// From the next step on, each car's throttles are its row of `throttles` (episodes ×
    /// nozzles, 0..=1) instead of its controller's, and it holds its (Hop, Boost) pair of
    /// `buttons`. The rules treat both as a controller's: interlock, Hop and Boost apply.
    fn set_controls(
        &mut self,
        throttles: PyReadonlyArray2<'_, f32>,
        buttons: Vec<(bool, bool)>,
    ) -> PyResult<()> {
        let throttles = throttles.as_array();
        let expected = (self.flights.len(), NOZZLE_COUNT);
        if throttles.dim() != expected {
            return Err(refuse(&format!(
                "throttles must have shape {expected:?}, not {:?}",
                throttles.dim()
            )));
        }
        if !throttles.iter().all(|value| (0.0..=1.0).contains(value)) {
            return Err(refuse("throttles must be numbers from 0 to 1"));
        }
        if buttons.len() != self.flights.len() {
            return Err(refuse("buttons needs one (hop, boost) pair per car"));
        }
        for ((flight, row), (hop, boost)) in
            self.flights.iter_mut().zip(throttles.rows()).zip(buttons)
        {
            for (value, given) in flight.throttles.iter_mut().zip(row) {
                *value = *given;
            }
            flight.pilot = Pilot::Caller;
            flight.episode.hold_buttons(HeldButtons { hop, boost });
        }
        Ok(())
    }

    /// Where every car starts; place them once, before the first step.
    fn placements<'py>(&self, py: Python<'py>) -> PyResult<Placements<'py>> {
        let placements = self
            .flights
            .iter()
            .map(|flight| placement(&flight.episode, &self.plain).map(Some))
            .collect::<Result<Vec<_>, _>>()
            .map_err(|error| refuse(&error))?;
        placements_arrays(py, &placements)
    }

    /// Each car's course as course-file JSON, for a recording; empty without a course.
    fn course_jsons(&self) -> PyResult<Vec<String>> {
        self.flights
            .iter()
            .map(|flight| {
                flight
                    .episode
                    .course()
                    .map_or(Ok(String::new()), CourseSpec::to_json)
                    .map_err(|error| refuse(&error.to_string()))
            })
            .collect()
    }

    /// Each car's drawn values as a JSON object, by name, for a recording.
    fn drawn_values_jsons(&self) -> PyResult<Vec<String>> {
        self.flights
            .iter()
            .map(|flight| {
                serde_json::to_string(&DrawnValues::of(flight.episode.variation()))
                    .map_err(|error| refuse(&error.to_string()))
            })
            .collect()
    }

    /// The controllers act (at 60 Hz) and each running episode starts a physics step;
    /// the cars marked false have finished.
    fn begin_physics_step<'py>(&mut self, py: Python<'py>) -> PyResult<Commands<'py>> {
        let flights = &mut self.flights;
        let commands: Vec<_> =
            py.detach(|| flights.par_iter_mut().map(begin_flight_step).collect());
        commands_arrays(py, &commands)
    }

    /// Ends the runs of the cars MuJoCo broke (before that step's
    /// `finish_physics_step`) as simulator faults.
    fn end_faulted(&mut self, cars: Vec<usize>) -> PyResult<()> {
        for index in cars {
            self.flights
                .get_mut(index)
                .ok_or_else(|| refuse(&format!("there is no car {index}")))?
                .faulted = true;
        }
        Ok(())
    }

    /// Applies the rules to the state the C++ cars reached (N × the row layout).
    fn finish_physics_step(
        &mut self,
        py: Python<'_>,
        rows: PyReadonlyArray2<'_, f32>,
    ) -> PyResult<()> {
        let rows = row_slice(&rows, self.flights.len())?;
        let flights = &mut self.flights;
        py.detach(|| {
            flights
                .par_iter_mut()
                .zip(rows.par_chunks_exact(ROW_LEN))
                .enumerate()
                .filter(|(_, (flight, _))| flight.running())
                .try_for_each(|(index, (flight, row))| {
                    flight.episode.finish_external_step(&read_row(index, row)?);
                    flight.watch.stepped(&flight.episode);
                    Ok::<(), String>(())
                })
        })
        .map_err(PyValueError::new_err)
    }

    /// What each controller would see now (N × the observation layout).
    fn observations<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyArray2<f32>>> {
        let observations: Vec<_> = self
            .flights
            .iter_mut()
            .map(|flight| flight.episode.observe())
            .collect();
        observations_array(py, &observations)
    }

    /// What the controllers did and what happened on the latest step, for a recording.
    /// `active` is from that step's `begin_physics_step`: the rows of the other cars are
    /// zero and they have no events.
    fn control_records<'py>(
        &self,
        py: Python<'py>,
        active: PyReadonlyArray1<'py, bool>,
    ) -> PyResult<ControlRecords<'py>> {
        let active = active.as_array();
        if active.len() != self.flights.len() {
            return Err(refuse("active must have one flag per car"));
        }
        let mut rows = Vec::with_capacity(self.flights.len() * CONTROL_LEN);
        let mut events = Vec::new();
        for (car, (flight, &stepped)) in self.flights.iter().zip(active).enumerate() {
            if !stepped {
                rows.extend([0.0; CONTROL_LEN]);
                continue;
            }
            rows.extend(control_row(flight));
            for event in flight.episode.step_events() {
                let json =
                    serde_json::to_string(event).map_err(|error| refuse(&error.to_string()))?;
                events.push((car, json));
            }
        }
        Ok((table(py, self.flights.len(), CONTROL_LEN, rows)?, events))
    }

    /// True while an episode is still running.
    fn stepping(&self) -> bool {
        self.flights.iter().any(Flight::running)
    }

    /// The report `run_eval` returns, `{"summary": …, "episodes": […]}`, with the
    /// summary's `simulator_faults` and `situations`, `simulator_fault` on a broken car's
    /// row, and `run_facts`: one `RunFacts` per episode, in the rows' order.
    fn report(&self) -> PyResult<String> {
        if self.stepping() {
            return Err(refuse("some episodes are still running"));
        }
        let results: Vec<EpisodeResult> = self
            .flights
            .iter()
            .map(|flight| flight.episode.result())
            .collect();
        let run_facts: Vec<RunFacts> = self
            .flights
            .iter()
            .zip(&results)
            .map(|(flight, result)| flight.watch.facts(&flight.episode, result))
            .collect();
        let summary = MujocoSummary {
            summary: summarise(&results),
            simulator_faults: self.flights.iter().filter(|flight| flight.faulted).count(),
            situations: summarise_situations(
                run_facts
                    .iter()
                    .zip(results.iter().map(|result| result.success)),
            ),
        };
        let episodes: Vec<EvalRow> = results
            .into_iter()
            .zip(&self.flights)
            .map(|(result, flight)| EvalRow {
                result,
                simulator_fault: flight.faulted,
            })
            .collect();
        let mut report = serde_json::json!({
            "summary": summary,
            "episodes": episodes,
            "run_facts": run_facts,
        });
        if let Some(rejected_seeds) = &self.rejected_seeds {
            report["rejected_seeds"] = serde_json::json!(rejected_seeds);
        }
        Ok(report.to_string())
    }
}

impl MujocoEval {
    /// A started episode for each (seed, pilot), on `course` if given; a stage G seed that
    /// is impossible gets none.
    fn flying(
        config: &SimConfig,
        course: Option<&CourseSpec>,
        boost: bool,
        pilots: impl Iterator<Item = (u64, Pilot)>,
    ) -> PyResult<Self> {
        let training = &config.training;
        let (scenarios, stage) = (&training.scenarios, config.stage);
        if stage == Stage::G && course.is_some() {
            return Err(refuse("stage G lays its own course: leave course_json out"));
        }
        if stage == Stage::G && matches!(config.change, Some(CarChange::StuckNozzle(_))) {
            return Err(refuse(
                "a stuck_nozzle change does not apply to stage G, whose scenarios decide \
                 their own: set obstacles.conditions.stuck_nozzle instead",
            ));
        }
        let mut rejected_seeds = Vec::new();
        let flights = pilots
            .map(|(seed, pilot)| {
                if stage == Stage::G {
                    let scenario = eval_scenario(config, seed)?;
                    if verdict_of(config, &scenario) == ScenarioVerdict::Impossible {
                        rejected_seeds.push(seed);
                        return Ok(None);
                    }
                    return scenario_flight(config, scenario, pilot, boost)
                        .map(Some)
                        .map_err(|problem| refuse(&format!("episode seed {seed}: {problem}")));
                }
                let variation = eval_variation(config, seed)?;
                let failed =
                    |error: PlaceCarError| refuse(&format!("episode seed {seed}: {error}"));
                let mut episode = match course {
                    Some(course) => {
                        Episode::start_on_course(&variation, scenarios, stage, course, seed)
                    }
                    None => Episode::start(&variation, scenarios, stage, seed),
                }
                .map_err(failed)?;
                episode.add_outside_forces(scenarios);
                episode.hold_buttons(HeldButtons { hop: false, boost });
                Ok(Some(Flight {
                    episode,
                    scenario: None,
                    pilot,
                    throttles: [0.0; NOZZLE_COUNT],
                    faulted: false,
                    watch: FlightWatch::new(plain_nozzles(&training.vehicle)),
                }))
            })
            .filter_map(PyResult::transpose)
            .collect::<PyResult<Vec<_>>>()?;
        let plain = EpisodeVariation::none(&training.vehicle, training.mode);
        Ok(MujocoEval {
            flights,
            plain,
            rejected_seeds: (stage == Stage::G).then_some(rejected_seeds),
            car: config.car.clone(),
            mode_name: config.mode_name.clone(),
        })
    }
}

/// What the physical limit says of each of `seeds`' stage G scenarios as an eval flies
/// them: "impossible", "unknown" or "not_ruled_out" (`nl_rules::scenario_verdict`).
#[pyfunction]
pub fn scenario_verdicts(config_json: &str, seeds: Vec<u64>) -> PyResult<Vec<&'static str>> {
    let config = trusted_config(config_json)?;
    seeds
        .into_iter()
        .map(|seed| Ok(verdict_of(&config, &eval_scenario(&config, seed)?).name()))
        .collect()
}

/// Draws and builds `seed`'s stage G scenario, impossible or not, to refuse settings that
/// cannot fly.
#[pyfunction]
pub fn check_scenario(config_json: &str, seed: u64) -> PyResult<()> {
    let config = trusted_config(config_json)?;
    let scenario = eval_scenario(&config, seed)?;
    scenario_flight(&config, scenario, Pilot::Caller, false)
        .map(|_| ())
        .map_err(|problem| refuse(&format!("episode seed {seed}: {problem}")))
}

fn trusted_config(config_json: &str) -> PyResult<SimConfig> {
    let mut config = parse_sim_config(config_json).map_err(PyValueError::new_err)?;
    keep_trusted_pieces(&mut config)?;
    Ok(config)
}

/// The stage G scenario an eval flies for `seed`.
fn eval_scenario(config: &SimConfig, seed: u64) -> PyResult<Scenario> {
    let variation = eval_variation(config, seed)?;
    generate_scenario(&variation, &config.training.scenarios, seed)
        .map_err(|error| refuse(&format!("episode seed {seed}: {error}")))
}

fn verdict_of(config: &SimConfig, scenario: &Scenario) -> ScenarioVerdict {
    judge_scenario(scenario, &config.training.vehicle, config.training.mode)
}

/// Everything an episode drew, by the names a recording keeps it under.
#[derive(Serialize)]
struct DrawnValues {
    #[serde(flatten)]
    car: CarValues,
    wind_strength: f32,
    wind_direction_yaw_rad: f32,
}

impl DrawnValues {
    fn of(variation: &EpisodeVariation) -> DrawnValues {
        DrawnValues {
            car: CarValues::of(variation),
            wind_strength: variation.wind.strength,
            wind_direction_yaw_rad: variation.wind.direction_yaw_rad,
        }
    }
}

/// A saved scenario's text, checked against the config it is to fly with.
fn read_scenario(config: &SimConfig, text: &str) -> Result<Scenario, String> {
    let file = ScenarioFile::from_json_str(text).map_err(|error| error.to_string())?;
    let wanted = [
        ("car", &file.car, &config.car),
        ("mode", &file.mode, &config.mode_name),
    ];
    for (field, saved, flying) in wanted {
        if saved != flying {
            return Err(format!(
                "scenario.json: {field}: is {saved:?}, but this run flies {flying:?}"
            ));
        }
    }
    Ok(file.scenario)
}

/// The flight of `scenario`, whether drawn from a seed or read from a file.
fn scenario_flight(
    config: &SimConfig,
    scenario: Scenario,
    pilot: Pilot,
    boost: bool,
) -> Result<Flight, String> {
    let training = &config.training;
    let mut episode = Episode::from_scenario(
        &training.vehicle,
        training.mode,
        &training.scenarios,
        &scenario,
    )
    .map_err(|error| error.to_string())?;
    episode.hold_buttons(HeldButtons { hop: false, boost });
    Ok(Flight {
        episode,
        scenario: Some(scenario),
        pilot,
        throttles: [0.0; NOZZLE_COUNT],
        faulted: false,
        watch: FlightWatch::new(plain_nozzles(&training.vehicle)),
    })
}

/// The nozzles the plain car has (`FlightWatch::new`).
fn plain_nozzles(vehicle: &VehicleConfig) -> [bool; NOZZLE_COUNT] {
    std::array::from_fn(|index| vehicle.thrusters.nozzles[index].max_force_n > 0.0)
}

/// Moves every flight to its row of `starts` (flights × `START_LEN`). `own_course` says
/// the caller gave the course, not the stage.
fn place_starts(
    flights: &mut [Flight],
    starts: &PyReadonlyArray2<'_, f32>,
    own_course: bool,
) -> PyResult<()> {
    let starts = starts.as_array();
    let expected = (flights.len(), START_LEN);
    if starts.dim() != expected {
        let problem = format!(
            "starts must have shape {expected:?}, not {:?}",
            starts.dim()
        );
        return Err(refuse(&problem));
    }
    for (index, (flight, row)) in flights.iter_mut().zip(starts.rows()).enumerate() {
        let stage_course = flight.episode.course().is_some() && !own_course;
        if stage_course || flight.episode.driver().is_some() {
            return Err(refuse(
                "starts are only for stages on flat ground, or a given course with no driver",
            ));
        }
        let mut values = row.iter().copied();
        let mut take = || values.next().unwrap_or_default();
        let position_m = std::array::from_fn(|_| take());
        let rotation_xyzw: [f32; 4] = std::array::from_fn(|_| take());
        let velocity_m_s = std::array::from_fn(|_| take());
        let spin_rad_s = std::array::from_fn(|_| take());
        let length = rotation_xyzw.iter().map(|q| q * q).sum::<f32>().sqrt();
        if (length - 1.0).abs() > UNIT_TOLERANCE {
            return Err(refuse(&format!(
                "starts row {index}: the rotation must be a unit quaternion"
            )));
        }
        flight
            .episode
            .place_start(position_m, rotation_xyzw, velocity_m_s, spin_rad_s)
            .map_err(|error| refuse(&format!("starts row {index}: {error}")))?;
    }
    Ok(())
}

/// One flight's control row, laid out as `CONTROL_FIELDS`.
fn control_row(flight: &Flight) -> [f32; CONTROL_LEN] {
    let (ai_in_control, out_of_envelope, allocation) = match &flight.pilot {
        Pilot::Controller(ControllerKind::Pd(pd)) => (false, false, pd.last_allocation()),
        Pilot::Controller(ControllerKind::Hybrid(hybrid)) => (
            hybrid.ai_in_control(),
            hybrid.policy_out_of_envelope(),
            hybrid.pd_allocation(),
        ),
        _ => (false, false, None),
    };
    let flag = |value: bool| f32::from(u8::from(value));
    let requested = allocation.map_or([0.0; WRENCH_SIZE], |a| a.requested_wrench);
    let predicted = allocation.map_or([0.0; WRENCH_SIZE], |a| a.predicted_wrench);
    let saturated = allocation.map_or([false; NOZZLE_COUNT], |a| a.saturated);
    let values = flight
        .throttles
        .into_iter()
        .chain([ai_in_control, out_of_envelope, allocation.is_some()].map(flag))
        .chain(requested)
        .chain(predicted)
        .chain(saturated.map(flag))
        .chain([
            allocation.map_or(0.0, |a| a.iterations as f32),
            flag(allocation.is_some_and(|a| a.thrusters_locked)),
        ]);
    let mut row = [0.0; CONTROL_LEN];
    for (slot, value) in row.iter_mut().zip(values) {
        *slot = value;
    }
    row
}

/// The pilot's turn and the start of one physics step; None once the episode ended.
fn begin_flight_step(flight: &mut Flight) -> Option<PhysicsCommand> {
    if flight.faulted {
        return None;
    }
    if flight.episode.status() == EpisodeStatus::Running && flight.episode.world().is_control_step()
    {
        flight.throttles = match &mut flight.pilot {
            Pilot::Controller(controller) => {
                let ctx = ctx_for_episode(&mut flight.episode, InputFrame::default());
                controller.act(&ctx)
            }
            Pilot::Plan(rows) => rows.next().unwrap_or([0.0; NOZZLE_COUNT]),
            Pilot::Caller => flight.throttles,
        };
        if let Pilot::Controller(ControllerKind::Hybrid(hybrid)) = &flight.pilot {
            let spin_rad_s = flight.episode.car_state().spin_rad_s();
            let events = &flight.episode.variation().vehicle.events;
            flight.watch.controlled(
                hybrid.ai_in_control(),
                spin_rad_s,
                events.save_max_spin_rad_s,
            );
        }
    }
    let command = flight.episode.begin_external_step(flight.throttles);
    if let Some(command) = &command {
        flight.watch.commanded(command.throttles);
    }
    command
}

fn refuse(problem: &str) -> PyErr {
    PyValueError::new_err(format!("MuJoCo episodes: {problem}"))
}

/// Keeps generated courses to the pieces whose hits can be trusted
/// (docs/research/hard-hits.md). A course given by hand is not filtered.
fn keep_trusted_pieces(config: &mut SimConfig) -> PyResult<()> {
    let scenarios = &mut config.training.scenarios;
    *scenarios = scenarios
        .with_trusted_pieces_only()
        .map_err(|error| refuse(&error.to_string()))?;
    Ok(())
}

/// The car and world of the eval episode with `seed`: randomized as `run_eval` does, or
/// the plain one with the config's fixed change.
fn eval_variation(config: &SimConfig, seed: u64) -> PyResult<EpisodeVariation> {
    let training = &config.training;
    let randomization = training
        .randomize
        .then_some(&training.scenarios.randomization);
    let mut variation =
        EpisodeVariation::for_seed(randomization, &training.vehicle, training.mode, seed);
    if let Some(change) = config.change {
        variation
            .apply(change)
            .map_err(|error| refuse(&error.to_string()))?;
    }
    Ok(variation)
}

fn thread_pool(threads: usize) -> PyResult<ThreadPool> {
    ThreadPoolBuilder::new()
        .num_threads(threads)
        .build()
        .map_err(|error| refuse(&format!("threads: {error}")))
}

/// The car of a freshly started episode, as `cpp/` places it. A driven car rolls in on
/// wheels that already turn at its speed, so it does not start with a skid.
fn placement(episode: &Episode, plain: &EpisodeVariation) -> Result<Placement, String> {
    let (world, variation) = (episode.world(), episode.variation());
    let wheel_spin_rad_s = if episode.driver().is_some() {
        world.forward_speed_m_s() / variation.vehicle.wheels.radius_m
    } else {
        0.0
    };
    let course = episode
        .course()
        .map(course_solids)
        .transpose()
        .map_err(|error| error.to_string())?
        .filter(|solids| !solids.is_empty());
    let level = world.wind_level();
    let wind = [
        level.mean_speed_m_s,
        level.gust_std_m_s,
        level.gust_time_constant_s,
        world.wind_direction_yaw_rad(),
    ];
    let pose = world.chassis_pose();
    let mut values = pose
        .position_m
        .into_iter()
        .chain(pose.rotation_xyzw)
        .chain(world.linear_velocity_m_s())
        .chain(world.angular_velocity_rad_s())
        .chain([world.air_kg(), wheel_spin_rad_s]);
    Ok(Placement {
        pose: std::array::from_fn(|_| values.next().unwrap_or_default()),
        car: car_row(variation, plain),
        course,
        wind,
        seed: episode.seed(),
    })
}

/// `variation`'s car laid out as `CAR_FIELDS`, or None for the plain car and ground.
fn car_row(variation: &EpisodeVariation, plain: &EpisodeVariation) -> Option<[f32; CAR_LEN]> {
    let EpisodeVariation {
        vehicle,
        mode,
        ground_friction,
        ..
    } = variation;
    if *vehicle == plain.vehicle && *mode == plain.mode && *ground_friction == plain.ground_friction
    {
        return None;
    }
    let chassis = &vehicle.chassis;
    let mut values = [chassis.dry_mass_kg]
        .into_iter()
        .chain(chassis.center_of_mass_offset_m)
        .chain(chassis.inertia_kg_m2)
        .chain(vehicle.thrusters.nozzles.iter().map(|n| n.max_force_n))
        .chain([
            vehicle.thrusters.valve_time_constant_s,
            vehicle.wheels.friction_slip,
            *ground_friction,
            mode.thrust_scale,
            f32::from(u8::from(mode.unlimited_air)),
            mode.tank_capacity_kg,
        ]);
    Some(std::array::from_fn(|_| values.next().unwrap_or_default()))
}

fn placements_arrays<'py>(
    py: Python<'py>,
    placements: &[Option<Placement>],
) -> PyResult<Placements<'py>> {
    let mask: Vec<bool> = placements.iter().map(Option::is_some).collect();
    let poses = placements
        .iter()
        .flat_map(|placement| placement.as_ref().map_or([0.0; PLACEMENT_LEN], |p| p.pose))
        .collect();
    let cars: Vec<Option<[f32; CAR_LEN]>> = placements
        .iter()
        .map(|placement| placement.as_ref().and_then(|p| p.car))
        .collect();
    let drawn: Vec<bool> = cars.iter().map(Option::is_some).collect();
    let rows = cars
        .iter()
        .flat_map(|car| car.unwrap_or([0.0; CAR_LEN]))
        .collect();
    let courses = placements
        .iter()
        .enumerate()
        .filter_map(|(car, placement)| {
            let solids = placement.as_ref()?.course.as_ref()?;
            Some(car_course(car, solids))
        })
        .collect();
    let winds = placements
        .iter()
        .flat_map(|placement| placement.as_ref().map_or([0.0; WIND_LEN], |p| p.wind))
        .collect();
    let seeds: Vec<u64> = placements
        .iter()
        .map(|placement| placement.as_ref().map_or(0, |p| p.seed))
        .collect();
    Ok((
        mask.into_pyarray(py),
        table(py, placements.len(), PLACEMENT_LEN, poses)?,
        drawn.into_pyarray(py),
        table(py, placements.len(), CAR_LEN, rows)?,
        courses,
        table(py, placements.len(), WIND_LEN, winds)?,
        seeds.into_pyarray(py),
    ))
}

fn car_course(car: usize, solids: &CourseSolids) -> CarCourse {
    let boxes = solids
        .boxes
        .iter()
        .map(|solid| {
            let mut values = solid
                .centre_m
                .into_iter()
                .chain(solid.half_size_m)
                .chain(solid.rotation_xyzw);
            std::array::from_fn(|_| values.next().unwrap_or_default())
        })
        .collect();
    let patches = solids
        .patches
        .iter()
        .map(|patch| {
            let [x, y, z] = patch.pos_m;
            [
                x,
                y,
                z,
                patch.yaw_rad,
                patch.length_m,
                patch.width_m,
                patch.grip,
            ]
        })
        .collect();
    (car, boxes, solids.hulls.clone(), patches)
}

fn commands_arrays<'py>(
    py: Python<'py>,
    commands: &[Option<PhysicsCommand>],
) -> PyResult<Commands<'py>> {
    let active: Vec<bool> = commands.iter().map(Option::is_some).collect();
    let flat = commands
        .iter()
        .flat_map(|command| command.unwrap_or_default().to_row())
        .collect();
    let rows = Array2::from_shape_vec((commands.len(), COMMAND_LEN), flat)
        .map_err(|error| refuse(&error.to_string()))?;
    Ok((rows.into_pyarray(py), active.into_pyarray(py)))
}

/// The rows as one contiguous slice, checking the shape.
fn row_slice<'a>(rows: &'a PyReadonlyArray2<'_, f32>, cars: usize) -> PyResult<&'a [f32]> {
    let shape = rows.as_array().dim();
    if shape != (cars, ROW_LEN) {
        let problem = format!("rows must have shape ({cars}, {ROW_LEN}), not {shape:?}");
        return Err(refuse(&problem));
    }
    rows.as_slice().map_err(|error| refuse(&error.to_string()))
}

fn read_row(car: usize, row: &[f32]) -> Result<PhysicsSample, String> {
    PhysicsSample::from_row(row).map_err(|error| format!("car {car}: {error}"))
}

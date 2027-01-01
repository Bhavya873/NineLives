//! Domain randomization (SPEC §9.8): every training episode gets its own car and world,
//! drawn from the ranges in `[randomization]` of scenarios.toml, so the policy cannot
//! overfit one exact car. Draws come from the episode seed on a ChaCha8 stream of their
//! own, so an episode seed always gives the same variation (CONTRIBUTING.md rule 2). The
//! `Episode` applies a variation: car, mode, ground and wind at the start, then
//! actuation latency and observation noise while it runs.
//!
//! Every part is drawn even when `[randomization.vary]` switches it off, and the draw
//! thrown away, so switching one part never changes another.

use rand::{RngExt, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::de::Error as _;
use serde::{Deserialize, Deserializer, Serialize};
use std::collections::BTreeMap;

use crate::car_state::{CarState, MAX_HEIGHT_M};
use crate::conventions::{NOZZLE_COUNT, NOZZLE_NAMES};
use crate::modes::ModeParams;
use crate::scenarios::draw;
use crate::vehicle_config::{NozzleConfig, VehicleConfig};
use crate::world::DEFAULT_GROUND_FRICTION;

/// The ChaCha8 stream for variation draws (Chaos uses 0, scenario starts 1).
const VARIATION_RNG_STREAM: u64 = 2;
/// The ChaCha8 stream for observation noise during the episode.
const NOISE_RNG_STREAM: u64 = 3;
/// The ChaCha8 stream for the tyre grip draw.
const GRIP_RNG_STREAM: u64 = 15;
/// The ChaCha8 stream for the stuck nozzle draws.
const STUCK_NOZZLE_RNG_STREAM: u64 = 16;
/// The longest control delay a `CarChange` may ask for: one second of control steps.
pub const MAX_DELAY_CONTROL_STEPS: u32 = 60;

/// The `[randomization]` ranges. Pairs are [low, high], drawn evenly.
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RandomizationConfig {
    /// Multiplies the dry mass.
    pub mass_factor: [f32; 2],
    /// Largest centre-of-mass move along each body axis, in m.
    pub center_of_mass_offset_m: f32,
    /// Multiplies all three moments of inertia (one draw).
    pub inertia_factor: [f32; 2],
    /// Multiplies each nozzle's max force (one draw per nozzle).
    pub max_force_factor: [f32; 2],
    /// The valve time constant, in s.
    pub valve_time_constant_s: [f32; 2],
    /// Whole control steps of actuation delay, low and high inclusive.
    pub latency_control_steps: [u32; 2],
    /// Friction of the ground the body scrapes.
    pub ground_friction: [f32; 2],
    /// Wind strength as a fraction of the Storm level (0 calm, 1 Storm), [low, high].
    pub wind_strength: [f32; 2],
    /// Draw the mode (thrust scale, air, tank) each episode; false keeps the run's mode
    /// preset, for a policy trained for one mode (round 7).
    pub vary_mode: bool,
    /// The mode's thrust scale.
    pub thrust_scale: [f32; 2],
    /// Chance of an episode with unlimited air.
    pub unlimited_air_probability: f32,
    /// Tank size when air is limited, in kg.
    pub tank_capacity_kg: [f32; 2],
    /// Multiplies the tyres' `friction_slip`.
    pub tyre_grip_factor: [f32; 2],
    /// Chance that one nozzle, picked evenly, is stuck shut for the episode.
    pub stuck_nozzle_probability: f32,
    /// The `[randomization.vary]` table: which parts are drawn.
    pub vary: VaryParts,
    /// The `[randomization.noise]` table: observation noise sizes.
    pub noise: ObsNoise,
}

/// Which parts of the car and world an episode draws; false keeps the plain value.
/// The mode has its own switch, `vary_mode`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct VaryParts {
    pub mass: bool,
    pub center_of_mass: bool,
    pub inertia: bool,
    pub nozzle_force: bool,
    pub valve_lag: bool,
    pub control_delay: bool,
    pub ground_friction: bool,
    pub sensor_noise: bool,
    pub tyre_grip: bool,
    pub stuck_nozzle: bool,
}

/// Standard deviations of the Gaussian noise added to observation rows (SPEC §9.8).
#[derive(Debug, Clone, Copy, PartialEq, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ObsNoise {
    /// On `gravity_dir_body` (unit vector components).
    pub gravity_dir: f32,
    /// On `ang_vel_body`, in rad/s.
    pub spin_rad_s: f32,
    /// On `lin_vel_body`, in m/s.
    pub speed_m_s: f32,
    /// On `height`, in m.
    pub height_m: f32,
}

/// One episode's car and world.
#[derive(Debug, Clone, PartialEq)]
pub struct EpisodeVariation {
    /// The car this episode drives.
    pub vehicle: VehicleConfig,
    /// Its physics preset (thrust scale, tank).
    pub mode: ModeParams,
    /// Friction of the ground.
    pub ground_friction: f32,
    /// Control steps between a controller acting and the valves hearing it.
    pub latency_control_steps: usize,
    /// Sensor noise on what controllers see (all zero: none).
    pub obs_noise: ObsNoise,
    /// The wind: how strong, as a fraction of the Storm level, and which way it blows.
    pub wind: WindDraw,
    /// The nozzle stuck shut, if any: it gives no push in `vehicle`.
    pub stuck_nozzle: Option<StuckNozzle>,
}

/// A nozzle that no longer opens. The controller is not told, so what it had while
/// healthy is kept for the controller's model of the car.
#[derive(Debug, Clone, PartialEq)]
pub struct StuckNozzle {
    /// Its place in the nozzle order.
    pub index: usize,
    /// The nozzle before it stuck.
    pub healthy: NozzleConfig,
}

/// One fixed change to the plain car, for measuring where a controller starts to fail.
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
pub enum CarChange {
    /// Control steps of actuation delay.
    DelaySteps(u32),
    /// Multiplies the dry mass; inertia stays.
    MassFactor(f32),
    /// Multiplies the tyres' `friction_slip`.
    TyreGripFactor(f32),
    /// The nozzle at this place in the nozzle order is stuck shut; a config names it.
    StuckNozzle(#[serde(deserialize_with = "nozzle_by_name")] usize),
}

/// A nozzle's name, e.g. "L_FL", as its place in the nozzle order.
fn nozzle_by_name<'de, D: Deserializer<'de>>(deserializer: D) -> Result<usize, D::Error> {
    let name = String::deserialize(deserializer)?;
    NOZZLE_NAMES
        .iter()
        .position(|&known| known == name)
        .ok_or_else(|| D::Error::custom(format!("there is no nozzle {name:?}")))
}

/// Why a `CarChange` cannot be applied.
#[derive(Debug, PartialEq, thiserror::Error)]
pub enum CarChangeError {
    #[error("a delay of {0} control steps is above the limit of {MAX_DELAY_CONTROL_STEPS}")]
    DelayTooLong(u32),
    #[error("a car change factor must be a finite number above zero, not {0}")]
    BadFactor(f32),
    #[error("there is no nozzle {0}: they are numbered 0 to 9")]
    NoSuchNozzle(usize),
}

/// One episode's wind (SPEC §9.8): `strength` × the Storm level of `[wind]`, blowing
/// towards `direction_yaw_rad` (0 along world +X, positive turning left).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WindDraw {
    /// 0 is calm, 1 the full Storm level with its gusts.
    pub strength: f32,
    /// Where the wind blows towards, in rad.
    pub direction_yaw_rad: f32,
}

impl WindDraw {
    /// No wind.
    pub const CALM: WindDraw = WindDraw {
        strength: 0.0,
        direction_yaw_rad: 0.0,
    };
}

impl EpisodeVariation {
    /// No randomization: the given car and mode, default ground, no latency or noise.
    /// What eval and the game use.
    pub fn none(vehicle: &VehicleConfig, mode: ModeParams) -> EpisodeVariation {
        EpisodeVariation {
            vehicle: vehicle.clone(),
            mode,
            ground_friction: DEFAULT_GROUND_FRICTION,
            latency_control_steps: 0,
            obs_noise: ObsNoise::default(),
            wind: WindDraw::CALM,
            stuck_nozzle: None,
        }
    }

    /// Gives a stuck nozzle its push back.
    pub(crate) fn free_stuck_nozzle(&mut self) {
        if let Some(stuck) = self.stuck_nozzle.take() {
            self.vehicle.thrusters.nozzles[stuck.index] = stuck.healthy;
        }
    }

    /// Makes the nozzle at `index` give no push from now on.
    ///
    /// # Panics
    /// If `index` is not below `NOZZLE_COUNT`.
    pub(crate) fn stick_nozzle(&mut self, index: usize) {
        let nozzle = &mut self.vehicle.thrusters.nozzles[index];
        self.stuck_nozzle = Some(StuckNozzle {
            index,
            healthy: nozzle.clone(),
        });
        nozzle.max_force_n = 0.0;
    }

    /// Applies one fixed change.
    pub fn apply(&mut self, change: CarChange) -> Result<(), CarChangeError> {
        let factor = |value: f32| {
            if value.is_finite() && value > 0.0 {
                Ok(value)
            } else {
                Err(CarChangeError::BadFactor(value))
            }
        };
        match change {
            CarChange::DelaySteps(steps) if steps > MAX_DELAY_CONTROL_STEPS => {
                return Err(CarChangeError::DelayTooLong(steps));
            }
            CarChange::DelaySteps(steps) => self.latency_control_steps = steps as usize,
            CarChange::MassFactor(value) => self.vehicle.chassis.dry_mass_kg *= factor(value)?,
            CarChange::TyreGripFactor(value) => self.vehicle.wheels.friction_slip *= factor(value)?,
            CarChange::StuckNozzle(index) if index >= NOZZLE_COUNT => {
                return Err(CarChangeError::NoSuchNozzle(index));
            }
            CarChange::StuckNozzle(index) => self.stick_nozzle(index),
        }
        Ok(())
    }

    /// The variation of the episode with `seed`: drawn from `randomization` when given
    /// (training, `eval --dr`), otherwise none. Every runner picks it this way.
    pub fn for_seed(
        randomization: Option<&RandomizationConfig>,
        vehicle: &VehicleConfig,
        mode: ModeParams,
        seed: u64,
    ) -> EpisodeVariation {
        match randomization {
            Some(config) => sample_variation(config, vehicle, mode, seed),
            None => EpisodeVariation::none(vehicle, mode),
        }
    }
}

/// Everything an episode drew for its car and ground, by name: what a recording and a
/// saved scenario keep. The wind is kept apart.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CarValues {
    pub mass_kg: f32,
    pub center_of_mass_m: [f32; 3],
    pub inertia_kg_m2: [f32; 3],
    /// By nozzle name; a stuck nozzle's is 0.
    pub max_force_n: BTreeMap<String, f32>,
    pub valve_time_constant_s: f32,
    pub tyre_friction_slip: f32,
    pub ground_friction: f32,
    pub thrust_scale: f32,
    pub unlimited_air: bool,
    pub tank_capacity_kg: f32,
    pub latency_control_steps: usize,
    pub noise_gravity_dir: f32,
    pub noise_spin_rad_s: f32,
    pub noise_speed_m_s: f32,
    pub noise_height_m: f32,
    /// The stuck nozzle's name and what it could push while healthy.
    pub stuck_nozzle: Option<(String, f32)>,
}

impl CarValues {
    /// The values `variation` holds.
    pub fn of(variation: &EpisodeVariation) -> CarValues {
        let EpisodeVariation {
            vehicle,
            mode,
            ground_friction,
            latency_control_steps,
            obs_noise,
            wind: _,
            stuck_nozzle,
        } = variation;
        let chassis = &vehicle.chassis;
        let forces = vehicle.thrusters.nozzles.iter().map(|n| n.max_force_n);
        CarValues {
            mass_kg: chassis.dry_mass_kg,
            center_of_mass_m: chassis.center_of_mass_offset_m,
            inertia_kg_m2: chassis.inertia_kg_m2,
            max_force_n: NOZZLE_NAMES
                .map(str::to_string)
                .into_iter()
                .zip(forces)
                .collect(),
            valve_time_constant_s: vehicle.thrusters.valve_time_constant_s,
            tyre_friction_slip: vehicle.wheels.friction_slip,
            ground_friction: *ground_friction,
            thrust_scale: mode.thrust_scale,
            unlimited_air: mode.unlimited_air,
            tank_capacity_kg: mode.tank_capacity_kg,
            latency_control_steps: *latency_control_steps,
            noise_gravity_dir: obs_noise.gravity_dir,
            noise_spin_rad_s: obs_noise.spin_rad_s,
            noise_speed_m_s: obs_noise.speed_m_s,
            noise_height_m: obs_noise.height_m,
            stuck_nozzle: stuck_nozzle.as_ref().map(|stuck| {
                (
                    NOZZLE_NAMES[stuck.index].to_string(),
                    stuck.healthy.max_force_n,
                )
            }),
        }
    }

    /// The car and world these values make of `vehicle` in `mode`, in calm air.
    pub fn variation(&self, vehicle: &VehicleConfig, mode: ModeParams) -> EpisodeVariation {
        let mut varied = vehicle.clone();
        varied.chassis.dry_mass_kg = self.mass_kg;
        varied.chassis.center_of_mass_offset_m = self.center_of_mass_m;
        varied.chassis.inertia_kg_m2 = self.inertia_kg_m2;
        for (nozzle, name) in varied.thrusters.nozzles.iter_mut().zip(NOZZLE_NAMES) {
            if let Some(force_n) = self.max_force_n.get(name) {
                nozzle.max_force_n = *force_n;
            }
        }
        varied.thrusters.valve_time_constant_s = self.valve_time_constant_s;
        varied.wheels.friction_slip = self.tyre_friction_slip;
        let stuck_nozzle = self.stuck_nozzle.as_ref().and_then(|(name, healthy_n)| {
            let index = NOZZLE_NAMES.iter().position(|known| known == name)?;
            let mut healthy = varied.thrusters.nozzles[index].clone();
            healthy.max_force_n = *healthy_n;
            Some(StuckNozzle { index, healthy })
        });
        EpisodeVariation {
            vehicle: varied,
            mode: ModeParams {
                thrust_scale: self.thrust_scale,
                unlimited_air: self.unlimited_air,
                tank_capacity_kg: self.tank_capacity_kg,
                ..mode
            },
            ground_friction: self.ground_friction,
            latency_control_steps: self.latency_control_steps,
            obs_noise: ObsNoise {
                gravity_dir: self.noise_gravity_dir,
                spin_rad_s: self.noise_spin_rad_s,
                speed_m_s: self.noise_speed_m_s,
                height_m: self.noise_height_m,
            },
            wind: WindDraw::CALM,
            stuck_nozzle,
        }
    }
}

/// Draws the variation for the episode with `seed`, starting from the repo's car and
/// `mode` (whose Hop and Boost settings are kept).
pub fn sample_variation(
    config: &RandomizationConfig,
    vehicle: &VehicleConfig,
    mode: ModeParams,
    seed: u64,
) -> EpisodeVariation {
    let mut rng = stream_rng(seed, VARIATION_RNG_STREAM);
    let [fewest_steps, most_steps] = config.latency_control_steps;
    let varied_vehicle = vary_vehicle(config, vehicle, &mut rng);
    // Drawn even when the mode is kept, so every later draw is the same either way.
    let varied_mode = vary_mode(config, mode, &mut rng);
    let ground_friction = draw(&mut rng, config.ground_friction);
    let latency = rng.random_range(fewest_steps..=most_steps) as usize;
    let parts = config.vary;
    let mut variation = EpisodeVariation {
        vehicle: varied_vehicle,
        mode: if config.vary_mode { varied_mode } else { mode },
        ground_friction: if parts.ground_friction {
            ground_friction
        } else {
            DEFAULT_GROUND_FRICTION
        },
        latency_control_steps: if parts.control_delay { latency } else { 0 },
        obs_noise: if parts.sensor_noise {
            config.noise
        } else {
            ObsNoise::default()
        },
        wind: WindDraw {
            strength: draw(&mut rng, config.wind_strength),
            direction_yaw_rad: draw(&mut rng, [0.0, std::f32::consts::TAU]),
        },
        stuck_nozzle: None,
    };
    vary_tyre_grip(config, seed, &mut variation.vehicle);
    if let Some(index) = draw_stuck_nozzle(config, seed) {
        variation.stick_nozzle(index);
    }
    variation
}

/// Multiplies the tyres' grip by this seed's draw.
fn vary_tyre_grip(config: &RandomizationConfig, seed: u64, vehicle: &mut VehicleConfig) {
    let factor = draw(
        &mut stream_rng(seed, GRIP_RNG_STREAM),
        config.tyre_grip_factor,
    );
    if config.vary.tyre_grip {
        vehicle.wheels.friction_slip *= factor;
    }
}

/// The nozzle stuck shut in the episode with `seed`, if this seed has one.
fn draw_stuck_nozzle(config: &RandomizationConfig, seed: u64) -> Option<usize> {
    let mut rng = stream_rng(seed, STUCK_NOZZLE_RNG_STREAM);
    let stuck = rng.random_range(0.0..1.0) < config.stuck_nozzle_probability;
    let index = rng.random_range(0..NOZZLE_COUNT);
    (stuck && config.vary.stuck_nozzle).then_some(index)
}

/// The generator of one ChaCha8 stream of the episode seed.
fn stream_rng(seed: u64, stream: u64) -> ChaCha8Rng {
    let mut rng = ChaCha8Rng::seed_from_u64(seed);
    rng.set_stream(stream);
    rng
}

/// The generator for the observation noise of the episode with `seed`.
pub fn noise_rng(seed: u64) -> ChaCha8Rng {
    stream_rng(seed, NOISE_RNG_STREAM)
}

/// Adds Gaussian sensor noise (SPEC §9.8) to what a controller sees of the car: gravity
/// direction, spin, velocity and height. The observation is built from the noisy state,
/// so PD and the AI see the same noise. Zero noise leaves a value alone.
pub fn add_state_noise(state: &mut CarState, noise: &ObsNoise, rng: &mut ChaCha8Rng) {
    add_noise(&mut state.gravity_dir_body, noise.gravity_dir, rng);
    add_noise(
        &mut state.angular_velocity_body_rad_s,
        noise.spin_rad_s,
        rng,
    );
    add_noise(&mut state.linear_velocity_body_m_s, noise.speed_m_s, rng);
    let mut height = [state.height_m];
    add_noise(&mut height, noise.height_m, rng);
    state.height_m = height[0].clamp(0.0, MAX_HEIGHT_M);
}

/// Adds `sigma` × a standard normal draw to each value (nothing when sigma is 0).
fn add_noise(values: &mut [f32], sigma: f32, rng: &mut ChaCha8Rng) {
    if sigma == 0.0 {
        return;
    }
    for value in values {
        *value += sigma * gaussian(rng);
    }
}

/// Mass, inertia, centre of mass, nozzle forces and valve lag.
fn vary_vehicle(
    config: &RandomizationConfig,
    vehicle: &VehicleConfig,
    rng: &mut ChaCha8Rng,
) -> VehicleConfig {
    let parts = config.vary;
    let mut varied = vehicle.clone();
    let chassis = &mut varied.chassis;
    let mass_factor = draw(rng, config.mass_factor);
    if parts.mass {
        chassis.dry_mass_kg *= mass_factor;
    }
    let inertia_factor = draw(rng, config.inertia_factor);
    if parts.inertia {
        for moment in &mut chassis.inertia_kg_m2 {
            *moment *= inertia_factor;
        }
    }
    let offset = config.center_of_mass_offset_m;
    for axis in &mut chassis.center_of_mass_offset_m {
        let drawn = draw(rng, [-offset, offset]);
        if parts.center_of_mass {
            *axis = drawn;
        }
    }
    for nozzle in &mut varied.thrusters.nozzles {
        let factor = draw(rng, config.max_force_factor);
        if parts.nozzle_force {
            nozzle.max_force_n *= factor;
        }
    }
    let valve_time_constant_s = draw(rng, config.valve_time_constant_s);
    if parts.valve_lag {
        varied.thrusters.valve_time_constant_s = valve_time_constant_s;
    }
    varied
}

/// Thrust scale, and unlimited air or a tank size.
fn vary_mode(config: &RandomizationConfig, mode: ModeParams, rng: &mut ChaCha8Rng) -> ModeParams {
    let unlimited_air = rng.random_range(0.0..1.0) < config.unlimited_air_probability;
    ModeParams {
        thrust_scale: draw(rng, config.thrust_scale),
        unlimited_air,
        tank_capacity_kg: draw(rng, config.tank_capacity_kg),
        ..mode
    }
}

/// One draw from the standard normal distribution (Box–Muller).
pub(crate) fn gaussian(rng: &mut ChaCha8Rng) -> f32 {
    // 1 − u keeps the logarithm's argument in (0, 1].
    let u1: f32 = 1.0 - rng.random_range(0.0..1.0);
    let u2: f32 = rng.random_range(0.0..1.0);
    // libm keeps the noise bit-identical on every platform (CONTRIBUTING.md rule 2).
    (-2.0 * libm::logf(u1)).sqrt() * libm::cosf(std::f32::consts::TAU * u2)
}

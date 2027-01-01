//! What a controller (`nl_control`) and the stunt planner see of a world or an episode.

use nl_control::ControlCtx;
use nl_control::config::StuntConfig;
use nl_control::stunt::{PlannerInputs, StuntMode, forecast_settings};
use nl_rules::input::InputFrame;

use crate::episode::Episode;
use crate::obs::observe;
use crate::world::World;

/// What a controller sees of `world` now, with the driver's `input`: the game's context
/// (no latency, no sensor noise). Episodes use `ctx_for_episode` instead.
pub fn ctx_for_world(world: &World, input: InputFrame) -> ControlCtx {
    let state = world.car_state();
    ControlCtx {
        input,
        state,
        observation: observe(world, &state),
        actuators: Some(world.actuator_state()),
        landing: world.landing_view(),
    }
}

/// What a controller sees of a running episode: the state and observation with the
/// episode's sensor noise, and `prev_action` as last commanded (SPEC §9.8). Eval and
/// training use this, so PD and the AI see the same noisy car.
pub fn ctx_for_episode(episode: &mut Episode, input: InputFrame) -> ControlCtx {
    let (state, observation) = episode.controller_view();
    ControlCtx {
        input,
        state,
        observation,
        actuators: episode.actuator_state(),
        landing: episode.landing_view(),
    }
}

/// What `world` shows the stunt planner now, with the forecast made under `config`'s
/// sample spreads. `dt_s` is the time the planner's tick covers.
pub fn planner_inputs(world: &World, config: &StuntConfig, dt_s: f32) -> PlannerInputs {
    let mode = world.mode();
    PlannerInputs {
        time_s: world.time_s() as f32,
        dt_s,
        state: world.car_state(),
        air_kg: world.air_kg(),
        mode: if mode.unlimited_air {
            StuntMode::Arcade
        } else {
            StuntMode::Realistic
        },
        unlimited_air: mode.unlimited_air,
        forecast: world.forecast_landing_with(&forecast_settings(config)),
    }
}

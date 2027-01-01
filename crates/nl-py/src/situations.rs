//! The rare situations an eval on MuJoCo counts (docs/run-analysis.md). A `FlightWatch`
//! follows one flight step by step; `summarise_situations` counts the runs that met each.
//! "In flight" means that nothing (wheels, body or roof) touched on the step.

use std::collections::BTreeMap;

use nl_rules::conventions::{INVERTED_TILT_DEG, NOZZLE_COUNT, NOZZLE_NAMES, PHYSICS_HZ};
use nl_sim::episode::{Episode, EpisodeResult};
use serde::Serialize;

/// A valve told to open at least this far is at its limit.
pub const THROTTLE_AT_LIMIT: f32 = 0.999;
/// The tank is low below this share of its capacity.
const LOW_AIR_SHARE: f32 = 0.10;
/// A shove this long before the landing, or less, is a late one.
const LATE_SHOVE_S: f32 = 0.5;
/// With fewer runs than this, a situation gets no success rate.
const MIN_CASES: usize = 100;

pub const SITUATION_COUNT: usize = 8;
/// The situations, in the order of `RunFacts`'s flags.
pub const SITUATION_NAMES: [&str; SITUATION_COUNT] = [
    "nozzle_at_limit",
    "low_air_in_flight",
    "two_wheels_first",
    "tilt_past_150",
    "stuck_lift_nozzle",
    "ai_pd_switch_in_spin",
    "shove_before_landing",
    "take_off_before_landing",
];

/// What the watch saw on the landing step.
struct Landing {
    step: u64,
    two_wheels_first: bool,
    late_shove: bool,
    after_take_off: bool,
}

/// One flight, as far as its situations and its run facts need it.
pub struct FlightWatch {
    /// The nozzles the plain car has; one with no force is never at its limit.
    has_nozzle: [bool; NOZZLE_COUNT],
    /// What the valves were told on the step being taken.
    valve_command: [f32; NOZZLE_COUNT],
    /// Who had the nozzles on the latest control step; None before it, or without a
    /// controller that switches.
    ai_in_control: Option<bool>,
    steps: u64,
    wheels_down: usize,
    touching: bool,
    /// The latest take-off left the ground from the wheels.
    took_off_from_wheels: bool,
    last_shove_step: Option<u64>,
    nozzle_at_limit: bool,
    low_air: bool,
    switch_in_spin: bool,
    closing_speed_m_s: f32,
    landing: Option<Landing>,
}

/// What an eval report says about one run beyond its row.
#[derive(Serialize)]
pub struct RunFacts {
    pub seed: u64,
    /// Counted from 1; None for a run that never landed.
    pub landing_step: Option<u64>,
    /// The fastest the body or roof closed on anything, as the crash rule judges it.
    pub closing_speed_m_s: f32,
    /// By name; None where the situation cannot apply to this run.
    pub situations: BTreeMap<&'static str, Option<bool>>,
}

impl FlightWatch {
    pub fn new(has_nozzle: [bool; NOZZLE_COUNT]) -> FlightWatch {
        FlightWatch {
            has_nozzle,
            valve_command: [0.0; NOZZLE_COUNT],
            ai_in_control: None,
            steps: 0,
            wheels_down: 0,
            touching: false,
            took_off_from_wheels: false,
            last_shove_step: None,
            nozzle_at_limit: false,
            low_air: false,
            switch_in_spin: false,
            closing_speed_m_s: 0.0,
            landing: None,
        }
    }

    /// Takes who has the nozzles after a control step of a controller that switches, and
    /// the car's spin as that controller saw it.
    pub fn controlled(&mut self, ai_in_control: bool, spin_rad_s: f32, max_spin_rad_s: f32) {
        let switched = self
            .ai_in_control
            .is_some_and(|before| before != ai_in_control);
        self.switch_in_spin |= switched && spin_rad_s > max_spin_rad_s;
        self.ai_in_control = Some(ai_in_control);
    }

    /// Takes what the valves are told on the step about to be taken.
    pub fn commanded(&mut self, valve_command: [f32; NOZZLE_COUNT]) {
        self.valve_command = valve_command;
    }

    /// Takes the step `episode` has just judged.
    pub fn stepped(&mut self, episode: &Episode) {
        self.steps += 1;
        self.closing_speed_m_s = self.closing_speed_m_s.max(episode.impact_speed_m_s());
        if episode.shoved() {
            self.last_shove_step = Some(self.steps);
        }
        let touching = episode.anything_touching();
        if self.touching && !touching {
            self.took_off_from_wheels = self.wheels_down > 0;
        }
        self.touching = touching;
        self.wheels_down = episode.car_state().wheels_down();
        if !touching {
            self.in_flight(episode);
        }
        if self.landing.is_none() && episode.landing_step().is_some() {
            self.landed();
        }
    }

    fn in_flight(&mut self, episode: &Episode) {
        self.nozzle_at_limit |= self
            .valve_command
            .iter()
            .zip(self.has_nozzle)
            .any(|(&command, present)| present && command >= THROTTLE_AT_LIMIT);
        let world = episode.world();
        self.low_air |= !world.mode().unlimited_air && world.air_fraction() < LOW_AIR_SHARE;
    }

    fn landed(&mut self) {
        let late_steps = (LATE_SHOVE_S * PHYSICS_HZ as f32).round() as u64;
        self.landing = Some(Landing {
            step: self.steps,
            two_wheels_first: self.wheels_down == 2,
            late_shove: self
                .last_shove_step
                .is_some_and(|shoved| self.steps - shoved < late_steps),
            after_take_off: self.took_off_from_wheels,
        });
    }

    /// The run's facts, for the episode this watched.
    pub fn facts(&self, episode: &Episode, result: &EpisodeResult) -> RunFacts {
        let landing = self.landing.as_ref();
        let limited_air = !episode.world().mode().unlimited_air;
        let stuck_lift = episode
            .variation()
            .stuck_nozzle
            .as_ref()
            .is_some_and(|stuck| NOZZLE_NAMES[stuck.index].starts_with("L_"));
        // In the order of `SITUATION_NAMES`.
        let flags: [Option<bool>; SITUATION_COUNT] = [
            Some(self.nozzle_at_limit),
            limited_air.then_some(self.low_air),
            landing.map(|landing| landing.two_wheels_first),
            Some(result.peak_tilt_deg > INVERTED_TILT_DEG),
            Some(stuck_lift),
            self.ai_in_control.map(|_| self.switch_in_spin),
            landing.map(|landing| landing.late_shove),
            Some(landing.is_some_and(|landing| landing.after_take_off)),
        ];
        RunFacts {
            seed: result.seed,
            landing_step: landing.map(|landing| landing.step),
            closing_speed_m_s: self.closing_speed_m_s,
            situations: SITUATION_NAMES.into_iter().zip(flags).collect(),
        }
    }
}

/// A situation's success rate, or why there is none.
#[derive(Debug, PartialEq, Serialize)]
#[serde(untagged)]
pub enum SuccessRate {
    Share(f32),
    TooFew(&'static str),
}

/// The runs that met one situation.
#[derive(Serialize)]
pub struct SituationCount {
    pub cases: usize,
    pub success_rate: SuccessRate,
}

/// `successes` of `cases` runs, as a rate where there are enough of them.
fn success_rate(successes: usize, cases: usize) -> SuccessRate {
    if cases < MIN_CASES {
        return SuccessRate::TooFew("too few to say");
    }
    SuccessRate::Share(successes as f32 / cases as f32)
}

/// Each situation's count over runs given as (facts, succeeded).
pub fn summarise_situations<'a>(
    runs: impl Iterator<Item = (&'a RunFacts, bool)> + Clone,
) -> BTreeMap<&'static str, SituationCount> {
    SITUATION_NAMES
        .into_iter()
        .map(|name| {
            let met = runs
                .clone()
                .filter(|(facts, _)| facts.situations[name] == Some(true));
            let cases = met.clone().count();
            let successes = met.filter(|(_, success)| *success).count();
            let count = SituationCount {
                cases,
                success_rate: success_rate(successes, cases),
            };
            (name, count)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const FAST_RAD_S: f32 = 2.0;
    const LIMIT_RAD_S: f32 = 1.5;

    fn watch() -> FlightWatch {
        FlightWatch::new([true; NOZZLE_COUNT])
    }

    #[test]
    fn a_hand_over_while_spinning_counts_and_a_calm_one_does_not() {
        let mut calm = watch();
        calm.controlled(false, FAST_RAD_S, LIMIT_RAD_S);
        calm.controlled(true, LIMIT_RAD_S, LIMIT_RAD_S);
        let mut spinning = watch();
        spinning.controlled(false, 0.0, LIMIT_RAD_S);
        spinning.controlled(true, FAST_RAD_S, LIMIT_RAD_S);

        assert!(!calm.switch_in_spin);
        assert!(spinning.switch_in_spin);
    }

    #[test]
    fn a_rate_needs_100_cases() {
        assert_eq!(success_rate(99, 99), SuccessRate::TooFew("too few to say"));
        assert_eq!(success_rate(25, 100), SuccessRate::Share(0.25));
    }
}

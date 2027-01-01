//! The Hybrid controller (DECISIONS 2026-10-21): the AI saves upsets, PD does the rest. A
//! `HybridGate` hands the nozzles to the AI when the car tilts past SPEC §7.9's upset
//! angle and back to PD once the car has settled the way a save needs. The game and both
//! eval runners share the gate, so the shipped controller is judged under the rule it runs.

use nl_rules::car_state::CarState;
use nl_rules::conventions::{CONTROL_DT_S, NOZZLE_COUNT, WHEEL_COUNT};
use nl_rules::vehicle_config::VehicleConfig;

use nl_rules::obs::Observation;

use crate::allocation::AllocationDiagnostics;
use crate::envelope::PolicyEnvelope;
use crate::{Ai, ControlCtx, Controller, Pd};

/// When the gate switches, read from vehicle.toml `[events]` (SPEC §7.9), so a trained
/// policy is never judged under a gate tuned after it. Only the hand-over tilt can be
/// moved, by controllers.toml `[hybrid]`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HybridGateSettings {
    /// The AI takes over above this tilt, in degrees (`upset_tilt_deg`).
    pub enter_tilt_deg: f32,
    /// PD takes back over only below this tilt, in degrees (`save_tilt_deg`)...
    pub release_tilt_deg: f32,
    /// ...turning slower than this, in rad/s (`save_max_spin_rad_s`)...
    pub release_spin_rad_s: f32,
    /// ...on all four wheels, held this long, in seconds (`save_hold_s`).
    pub release_hold_s: f32,
    /// Where the AI may be trusted (`[hybrid] policy_max_speed_m_s`); outside it PD flies.
    pub envelope: PolicyEnvelope,
}

impl HybridGateSettings {
    /// The settings from the car's upset and save thresholds.
    pub fn for_vehicle(vehicle: &VehicleConfig) -> HybridGateSettings {
        let events = &vehicle.events;
        HybridGateSettings {
            enter_tilt_deg: events.upset_tilt_deg,
            release_tilt_deg: events.save_tilt_deg,
            release_spin_rad_s: events.save_max_spin_rad_s,
            release_hold_s: events.save_hold_s,
            envelope: PolicyEnvelope::default(),
        }
    }

    /// These settings with the policy validated up to `max_speed_m_s` instead, if given
    /// (controllers.toml `[hybrid]`).
    pub fn with_policy_max_speed(self, max_speed_m_s: Option<f32>) -> HybridGateSettings {
        match max_speed_m_s {
            Some(max_speed_m_s) => HybridGateSettings {
                envelope: PolicyEnvelope { max_speed_m_s },
                ..self
            },
            None => self,
        }
    }

    /// These settings with the AI taking over past `enter_tilt_deg` instead, if given
    /// (controllers.toml `[hybrid]`).
    pub fn with_enter_tilt(self, enter_tilt_deg: Option<f32>) -> HybridGateSettings {
        match enter_tilt_deg {
            Some(enter_tilt_deg) => HybridGateSettings {
                enter_tilt_deg,
                ..self
            },
            None => self,
        }
    }
}

/// Decides each control step whether the AI or PD has the nozzles. A latch: it switches
/// to the AI at once, but back to PD only after a settled hold, so a bounce on landing
/// never flicks control back and forth.
#[derive(Debug, Clone, PartialEq)]
pub struct HybridGate {
    settings: HybridGateSettings,
    ai_in_control: bool,
    /// How long the car has been settled on its wheels while the AI is in control, in s.
    settled_s: f32,
    /// Whether the last `update` found the car outside the policy envelope.
    out_of_envelope: bool,
}

impl HybridGate {
    /// A gate with PD in control.
    pub fn new(settings: HybridGateSettings) -> HybridGate {
        HybridGate {
            settings,
            ai_in_control: false,
            settled_s: 0.0,
            out_of_envelope: false,
        }
    }

    /// Back to PD in control, at the start of an episode or on a respawn.
    pub fn reset(&mut self) {
        self.ai_in_control = false;
        self.settled_s = 0.0;
        self.out_of_envelope = false;
    }

    /// Updates the gate for one control step (`CONTROL_DT_S`) and says whether the AI
    /// has the nozzles. Call it once per control step with the state and observation the
    /// controllers see. The upset/settle latch runs by its normal rules throughout, but
    /// while the car is outside the policy envelope PD has the nozzles whatever the latch
    /// says, and the latch's choice applies again the moment the car is back inside.
    pub fn update(&mut self, state: &CarState, observation: &Observation) -> bool {
        self.out_of_envelope = self.settings.envelope.is_outside(state, observation);
        self.update_latch(state);
        self.ai_in_control()
    }

    fn update_latch(&mut self, state: &CarState) {
        if !self.ai_in_control {
            self.ai_in_control = self.is_upset(state);
            self.settled_s = 0.0;
            return;
        }
        self.settled_s = if self.is_settled(state) {
            self.settled_s + CONTROL_DT_S
        } else {
            0.0
        };
        if self.settled_s >= self.settings.release_hold_s {
            self.ai_in_control = false;
            self.settled_s = 0.0;
        }
    }

    /// True while the AI has the nozzles (as of the last `update`): the latch says AI and
    /// the car is inside the policy envelope.
    pub fn ai_in_control(&self) -> bool {
        self.ai_in_control && !self.out_of_envelope
    }

    /// True when the last `update` found the car outside the policy envelope.
    pub fn policy_out_of_envelope(&self) -> bool {
        self.out_of_envelope
    }

    /// Tilted past SPEC §7.9's upset angle. Being airborne alone is not enough: PD lands
    /// upright jumps and hops almost perfectly, and handing those to the AI as well cut
    /// Stage D success from 99% to 12% (EXPERIMENTS 2026-10-21).
    fn is_upset(&self, state: &CarState) -> bool {
        // Comparing cosines avoids acos; libm keeps it identical on every platform.
        state.up_alignment() < libm::cosf(self.settings.enter_tilt_deg.to_radians())
    }

    /// SPEC §7.9's save condition, without the hold: four wheels down, nearly level,
    /// barely turning.
    fn is_settled(&self, state: &CarState) -> bool {
        let level = state.up_alignment() > libm::cosf(self.settings.release_tilt_deg.to_radians());
        state.wheels_down() == WHEEL_COUNT
            && level
            && state.spin_rad_s() < self.settings.release_spin_rad_s
    }
}

/// PD and the gate: each control step PD acts (so its warm start stays current for a
/// hand-back), then the gate picks whether PD's throttles or the AI's go out. The game's
/// `Hybrid` and Hybrid-gated training (nl-py) both switch through this, so training
/// hands the AI exactly the steps the game does.
#[derive(Debug, Clone, PartialEq)]
pub struct HybridSwitch {
    gate: HybridGate,
    pd: Pd,
    pd_throttles: [f32; NOZZLE_COUNT],
}

impl HybridSwitch {
    /// `pd` behind a gate with `settings`; PD has the nozzles.
    pub fn new(pd: Pd, settings: HybridGateSettings) -> HybridSwitch {
        HybridSwitch {
            gate: HybridGate::new(settings),
            pd,
            pd_throttles: [0.0; NOZZLE_COUNT],
        }
    }

    /// Back to PD in control for the episode with `seed`.
    pub fn reset(&mut self, seed: u64) {
        self.gate.reset();
        self.pd.reset(seed);
        self.pd_throttles = [0.0; NOZZLE_COUNT];
    }

    /// One control step: PD acts on `ctx`, then the gate updates. True when the AI has
    /// the nozzles this step; otherwise send `pd_throttles()`.
    pub fn decide(&mut self, ctx: &ControlCtx) -> bool {
        self.pd_throttles = self.pd.act(ctx);
        self.gate.update(&ctx.state, &ctx.observation)
    }

    /// PD's throttles from the last `decide`, each in [0, 1].
    pub fn pd_throttles(&self) -> [f32; NOZZLE_COUNT] {
        self.pd_throttles
    }

    /// True while the AI has the nozzles.
    pub fn ai_in_control(&self) -> bool {
        self.gate.ai_in_control()
    }

    /// True when the last `decide` found the car outside the policy envelope.
    pub fn policy_out_of_envelope(&self) -> bool {
        self.gate.policy_out_of_envelope()
    }
}

/// The AI flies, PD drives: each control step the switch picks whose throttles go out.
#[derive(Debug, Clone, PartialEq)]
pub struct Hybrid {
    switch: HybridSwitch,
    ai: Ai,
}

impl Hybrid {
    /// PD and the AI (both built for the car) behind a gate with `settings`.
    pub fn new(pd: Pd, ai: Ai, settings: HybridGateSettings) -> Hybrid {
        Hybrid {
            switch: HybridSwitch::new(pd, settings),
            ai,
        }
    }

    /// True while the AI has the nozzles, for the HUD.
    pub fn ai_in_control(&self) -> bool {
        self.switch.ai_in_control()
    }

    /// True when the last control step found the car outside the policy envelope.
    pub fn policy_out_of_envelope(&self) -> bool {
        self.switch.policy_out_of_envelope()
    }

    /// What PD's allocation asked for and expects on the last control step, whether or
    /// not its throttles went out (`Pd::last_allocation`).
    pub fn pd_allocation(&self) -> Option<&AllocationDiagnostics> {
        self.switch.pd.last_allocation()
    }
}

impl Controller for Hybrid {
    fn reset(&mut self, seed: u64) {
        self.switch.reset(seed);
        self.ai.reset(seed);
    }

    fn act(&mut self, ctx: &ControlCtx) -> [f32; NOZZLE_COUNT] {
        if self.switch.decide(ctx) {
            self.ai.act(ctx)
        } else {
            self.switch.pd_throttles()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use nl_rules::obs::OBS_DIM;

    /// An observation with nothing clamped.
    const CALM: Observation = [0.0; OBS_DIM];

    /// The repo's thresholds: enter above 60°, release below 15° and 1.5 rad/s, held 0.5 s.
    fn settings() -> HybridGateSettings {
        HybridGateSettings {
            enter_tilt_deg: 60.0,
            release_tilt_deg: 15.0,
            release_spin_rad_s: 1.5,
            release_hold_s: 0.5,
            envelope: PolicyEnvelope::default(),
        }
    }

    /// A car tilted `tilt_deg` about its roll axis, with `wheels` of its wheels down.
    fn car(tilt_deg: f32, wheels: usize) -> CarState {
        let tilt_rad = tilt_deg.to_radians();
        let mut wheel_contact = [false; WHEEL_COUNT];
        for down in wheel_contact.iter_mut().take(wheels) {
            *down = true;
        }
        CarState {
            gravity_dir_body: [0.0, -tilt_rad.cos(), tilt_rad.sin()],
            wheel_contact,
            ..CarState::default()
        }
    }

    /// Control steps in `seconds`, rounded up.
    fn steps(seconds: f32) -> usize {
        (seconds / CONTROL_DT_S).ceil() as usize
    }

    #[test]
    fn a_car_driving_on_its_wheels_stays_with_pd() {
        let mut gate = HybridGate::new(settings());

        let ai = gate.update(&car(5.0, 4), &CALM);

        assert!(!ai);
    }

    #[test]
    fn one_wheel_lifting_on_a_bump_stays_with_pd() {
        let mut gate = HybridGate::new(settings());

        let ai = gate.update(&car(5.0, 3), &CALM);

        assert!(!ai);
    }

    #[test]
    fn an_upright_jump_stays_with_pd() {
        let mut gate = HybridGate::new(settings());

        let ai = gate.update(&car(20.0, 0), &CALM);

        assert!(!ai);
    }

    #[test]
    fn a_car_tumbling_past_the_upset_angle_in_the_air_hands_over_at_once() {
        let mut gate = HybridGate::new(settings());

        let ai = gate.update(&car(90.0, 0), &CALM);

        assert!(ai);
    }

    #[test]
    fn tipping_past_the_upset_angle_on_four_wheels_hands_over_to_the_ai() {
        let mut gate = HybridGate::new(settings());

        let ai_at_55 = gate.update(&car(55.0, 4), &CALM);
        let ai_at_65 = gate.update(&car(65.0, 4), &CALM);

        assert!(!ai_at_55);
        assert!(ai_at_65);
    }

    #[test]
    fn the_ai_keeps_control_until_the_car_has_settled_for_the_hold() {
        let mut gate = HybridGate::new(settings());
        gate.update(&car(90.0, 0), &CALM);

        for _ in 0..steps(0.5) - 1 {
            assert!(gate.update(&car(2.0, 4), &CALM));
        }
        let ai = gate.update(&car(2.0, 4), &CALM);

        assert!(!ai);
    }

    #[test]
    fn a_bounce_during_the_hold_restarts_it() {
        let mut gate = HybridGate::new(settings());
        gate.update(&car(90.0, 0), &CALM);
        for _ in 0..steps(0.4) {
            gate.update(&car(2.0, 4), &CALM);
        }

        gate.update(&car(2.0, 2), &CALM);
        for _ in 0..steps(0.4) {
            assert!(gate.update(&car(2.0, 4), &CALM));
        }
    }

    #[test]
    fn a_spinning_or_tilted_landing_does_not_count_as_settled() {
        let mut gate = HybridGate::new(settings());
        gate.update(&car(90.0, 0), &CALM);
        let mut spinning = car(2.0, 4);
        spinning.angular_velocity_body_rad_s = [0.0, 2.0, 0.0];

        for _ in 0..steps(1.0) {
            assert!(gate.update(&spinning, &CALM));
            assert!(gate.update(&car(20.0, 4), &CALM));
        }
    }

    #[test]
    fn reset_gives_the_nozzles_back_to_pd() {
        let mut gate = HybridGate::new(settings());
        gate.update(&car(90.0, 0), &CALM);

        gate.reset();

        assert!(!gate.ai_in_control());
    }

    /// An observation with the forward body velocity on its clamp bound.
    fn clamped() -> Observation {
        let mut observation = CALM;
        observation[6] = 60.0;
        observation
    }

    #[test]
    fn outside_the_envelope_pd_keeps_an_upset_and_the_ai_gets_it_back_when_it_clears() {
        let mut gate = HybridGate::new(settings());

        let ai_outside = gate.update(&car(90.0, 0), &clamped());
        let outside = gate.policy_out_of_envelope();
        let ai_back_inside = gate.update(&car(90.0, 0), &CALM);

        assert!(!ai_outside);
        assert!(outside);
        assert!(ai_back_inside);
        assert!(!gate.policy_out_of_envelope());
    }

    #[test]
    fn the_settle_hold_keeps_counting_by_the_normal_rules_outside_the_envelope() {
        let mut gate = HybridGate::new(settings());
        gate.update(&car(90.0, 0), &CALM);

        for _ in 0..steps(0.5) {
            assert!(!gate.update(&car(2.0, 4), &clamped()));
        }

        // The hold ran out while outside, so PD stays in charge once the car is back.
        assert!(!gate.update(&car(2.0, 4), &CALM));
    }

    #[test]
    fn a_car_past_the_speed_limit_is_outside_and_a_raised_limit_moves_it() {
        let fast = CarState {
            linear_velocity_body_m_s: [70.0, 0.0, 0.0],
            ..car(90.0, 0)
        };
        let mut default_gate = HybridGate::new(settings());
        let mut raised_gate = HybridGate::new(settings().with_policy_max_speed(Some(80.0)));

        assert!(!default_gate.update(&fast, &CALM));
        assert!(default_gate.policy_out_of_envelope());
        assert!(raised_gate.update(&fast, &CALM));
        assert!(!raised_gate.policy_out_of_envelope());
    }
}

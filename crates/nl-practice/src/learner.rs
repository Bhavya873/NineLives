//! The learner. Candidates are chosen on the practice cases only. Now and then the best
//! one is tried on the held-out cases and then the ordinary starts, and it replaces the
//! current version only if it saves more of the first and no fewer of the second. All of
//! this is done a few episodes at a time, so a worker can stop between steps.

use std::sync::Arc;

use nl_policy::{Policy, PolicyError};
use nl_sim::play_moment::{PlayMoment, PlayMomentError};
use nl_sim::world::PlaceCarError;
use rand::SeedableRng;
use rand_chacha::ChaCha8Rng;
use serde::Serialize;

use crate::cases::{Case, Set, moment_cases, ordinary_cases, side_of};
use crate::pilot::Pilot;
use crate::search::{Method, Search};

/// Episodes one `step` flies at most.
pub const EPISODES_PER_STEP: usize = 4;

/// Moments practised at most; adding one more forgets the oldest.
const MAX_MOMENTS: usize = 60;

/// Why practice could not start or take a moment.
#[derive(Debug, thiserror::Error)]
pub enum PracticeError {
    /// A policy file was refused.
    #[error(transparent)]
    Policy(#[from] PolicyError),
    /// A moment was refused.
    #[error(transparent)]
    Moment(#[from] PlayMomentError),
    /// A case could not be started.
    #[error(transparent)]
    Start(#[from] PlaceCarError),
    /// A built-in config is broken.
    #[error("practice: {0}")]
    Config(String),
}

/// Where practice stands. Saves are None until every case behind them has been flown.
/// "Before" is the shipped policy and "now" is the current version.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct PracticeProgress {
    /// Moments practised on.
    pub practised: usize,
    /// Moments held out.
    pub held_out: usize,
    /// Held-out cases: the held-out moments and their nudged copies.
    pub held_out_cases: usize,
    pub held_out_saves_before: Option<usize>,
    pub held_out_saves_now: Option<usize>,
    /// The fixed ordinary starts.
    pub ordinary_cases: usize,
    pub ordinary_saves_before: Option<usize>,
    pub ordinary_saves_now: Option<usize>,
    /// Candidates judged.
    pub tries: usize,
    /// New versions accepted.
    pub accepted: usize,
}

/// A candidate part-way through being judged on one set.
struct Trial {
    set: Set,
    policy: Arc<Policy>,
    /// The cases of `set` to fly (those the policy can change).
    cases: Vec<usize>,
    /// Whether each of the first cases was saved.
    saved: Vec<bool>,
    /// The saves over `cases` the candidate has to beat (ordinary: to equal).
    target: usize,
    /// The held-out result that let it through to the ordinary starts.
    held_out: Vec<(usize, bool)>,
}

impl Trial {
    /// True once the candidate passes or can no longer pass.
    fn is_decided(&self) -> bool {
        let saves = count(&self.saved);
        let best_possible = saves + self.cases.len() - self.saved.len();
        match self.set {
            Set::Practice | Set::HeldOut => {
                best_possible <= self.target || self.saved.len() == self.cases.len()
            }
            Set::Ordinary => best_possible < self.target || self.saved.len() == self.cases.len(),
        }
    }

    /// Meaningful once `is_decided`.
    fn passed(&self) -> bool {
        match self.set {
            Set::Practice | Set::HeldOut => count(&self.saved) > self.target,
            Set::Ordinary => count(&self.saved) >= self.target,
        }
    }

    /// Each flown case with its result.
    fn results(&self) -> Vec<(usize, bool)> {
        self.cases
            .iter()
            .copied()
            .zip(self.saved.iter().copied())
            .collect()
    }
}

/// A player's practice: their moments and their copy of the policy.
pub struct Practice {
    pilot: Pilot,
    shipped: Arc<Policy>,
    /// The current version.
    accepted: Arc<Policy>,
    /// The best candidate on the practice cases, ahead of `accepted` until the gate.
    parent: Arc<Policy>,
    search: Search,
    rng: ChaCha8Rng,
    /// The cases of each `Set`, in its order.
    cases: [Vec<Case>; 3],
    /// The moments' ids with their side, oldest first.
    moments: Vec<(u64, Set)>,
    trial: Option<Trial>,
    /// The parent's practice saves when the gate last saw it.
    gated_saves: usize,
    tries: usize,
    accepted_count: usize,
    episodes_flown: usize,
    /// A newly accepted version not yet taken.
    new_policy: Option<String>,
}

impl Practice {
    /// Practice for a player whose current version is `current_json`, with the shipped
    /// policy to compare against. The same inputs and `seed` give the same practice.
    pub fn new(
        shipped_json: &str,
        current_json: &str,
        seed: u64,
    ) -> Result<Practice, PracticeError> {
        Practice::with_ordinary(shipped_json, current_json, seed, ordinary_cases())
    }

    /// `new` with these ordinary starts (tests use a few).
    fn with_ordinary(
        shipped_json: &str,
        current_json: &str,
        seed: u64,
        ordinary: Vec<Case>,
    ) -> Result<Practice, PracticeError> {
        let shipped = Arc::new(Policy::from_json(shipped_json)?);
        let current = Policy::from_json(current_json)?;
        let accepted = if current == *shipped {
            Arc::clone(&shipped)
        } else {
            Arc::new(current)
        };
        Ok(Practice {
            pilot: Pilot::new()?,
            search: Search::new(Method::default(), &shipped.last_layer()),
            shipped,
            parent: Arc::clone(&accepted),
            accepted,
            rng: ChaCha8Rng::seed_from_u64(seed),
            cases: [Vec::new(), Vec::new(), ordinary],
            moments: Vec::new(),
            trial: None,
            gated_saves: 0,
            tries: 0,
            accepted_count: 0,
            episodes_flown: 0,
            new_policy: None,
        })
    }

    /// Searches by `method` from now on. The game keeps the default; the experiment
    /// compares the others.
    pub fn set_method(&mut self, method: Method) {
        self.search = Search::new(method, &self.shipped.last_layer());
    }

    /// Adds a moment's JSON and its nudged copies to its side of the split. A moment
    /// already added changes nothing. Refused, naming the field, like any play moment.
    pub fn add_moment(&mut self, json: &str) -> Result<(), PracticeError> {
        let moment = PlayMoment::from_json(json)?;
        let id = moment.seed();
        if self.moments.iter().any(|(known, _)| *known == id) {
            return Ok(());
        }
        if self.moments.len() == MAX_MOMENTS {
            self.forget_oldest_moment();
        }
        let side = side_of(&moment);
        self.moments.push((id, side));
        self.cases[side as usize].extend(moment_cases(&moment));
        self.restart_judging();
        Ok(())
    }

    /// Flies up to `EPISODES_PER_STEP` episodes. False when there is nothing left to do
    /// until another moment is added.
    pub fn step(&mut self) -> Result<bool, PracticeError> {
        for _ in 0..EPISODES_PER_STEP {
            if !self.fly_one()? {
                return Ok(false);
            }
        }
        Ok(true)
    }

    /// The text of a newly accepted policy, once; None if there is none.
    pub fn take_policy(&mut self) -> Option<String> {
        self.new_policy.take()
    }

    /// Episodes flown since the start.
    pub fn episodes_flown(&self) -> usize {
        self.episodes_flown
    }

    /// Where practice stands now.
    pub fn progress(&self) -> PracticeProgress {
        let held_out = &self.cases[Set::HeldOut as usize];
        let ordinary = &self.cases[Set::Ordinary as usize];
        let moments_on = |side: Set| self.moments.iter().filter(|(_, on)| *on == side).count();
        PracticeProgress {
            practised: moments_on(Set::Practice),
            held_out: moments_on(Set::HeldOut),
            held_out_cases: held_out.len(),
            held_out_saves_before: saves(held_out, |case| case.shipped),
            held_out_saves_now: saves(held_out, |case| case.accepted),
            ordinary_cases: ordinary.len(),
            ordinary_saves_before: saves(ordinary, |case| case.shipped),
            ordinary_saves_now: saves(ordinary, |case| case.accepted),
            tries: self.tries,
            accepted: self.accepted_count,
        }
    }

    /// Flies one episode: first whatever the current versions have not flown yet, then
    /// the next case of the trial. False if there is neither.
    fn fly_one(&mut self) -> Result<bool, PracticeError> {
        // With no moments there is nothing to compare the ordinary starts for.
        if self.moments.is_empty() {
            return Ok(false);
        }
        if self.fly_a_missing_result()? {
            return Ok(true);
        }
        if self.trial.is_none() {
            self.trial = self.next_trial()?;
        }
        let Some(mut trial) = self.trial.take() else {
            return Ok(false);
        };
        if let Some(&index) = trial.cases.get(trial.saved.len()) {
            let start = &self.cases[trial.set as usize][index].start;
            trial
                .saved
                .push(self.pilot.fly(start, &trial.policy)?.landed);
            self.episodes_flown += 1;
        }
        if trial.is_decided() {
            self.decide(trial);
        } else {
            self.trial = Some(trial);
        }
        Ok(true)
    }

    /// Flies one case that a version has no result for yet. False if there is none.
    fn fly_a_missing_result(&mut self) -> Result<bool, PracticeError> {
        for set in 0..self.cases.len() {
            for index in 0..self.cases[set].len() {
                let case = &self.cases[set][index];
                let needs_parent = set == Set::Practice as usize && case.parent.is_none();
                let policy = if case.shipped.is_none() {
                    &self.shipped
                } else if case.accepted.is_none() {
                    &self.accepted
                } else if needs_parent {
                    &self.parent
                } else {
                    continue;
                };
                let flight = self.pilot.fly(&case.start, policy)?;
                self.episodes_flown += 1;
                self.record(set, index, flight.landed, flight.ai_had_nozzles);
                return Ok(true);
            }
        }
        Ok(false)
    }

    /// Fills in the first missing result of a case, and any that must equal it.
    fn record(&mut self, set: usize, index: usize, landed: bool, ai_had_nozzles: bool) {
        let accepted_is_shipped = Arc::ptr_eq(&self.accepted, &self.shipped);
        let parent_is_accepted = Arc::ptr_eq(&self.parent, &self.accepted);
        let case = &mut self.cases[set][index];
        if case.shipped.is_none() {
            case.shipped = Some(landed);
            case.uses_ai = ai_had_nozzles;
            if accepted_is_shipped || !ai_had_nozzles {
                case.accepted = Some(landed);
                if parent_is_accepted || !ai_had_nozzles {
                    case.parent = Some(landed);
                }
            }
        } else if case.accepted.is_none() {
            case.accepted = Some(landed);
            if parent_is_accepted {
                case.parent = Some(landed);
            }
        } else {
            case.parent = Some(landed);
        }
    }

    /// The gate if the parent has earned it, else a new candidate; None if neither the
    /// gate nor any change could save more.
    fn next_trial(&mut self) -> Result<Option<Trial>, PracticeError> {
        let practice = &self.cases[Set::Practice as usize];
        let changeable = ai_cases(practice);
        let parent_saves = saves_over(practice, &changeable, |case| case.parent);
        let accepted_saves = saves_over(practice, &changeable, |case| case.accepted);
        let held_out = ai_cases(&self.cases[Set::HeldOut as usize]);
        if parent_saves > accepted_saves.max(self.gated_saves) && !held_out.is_empty() {
            self.gated_saves = parent_saves;
            let target = saves_over(&self.cases[Set::HeldOut as usize], &held_out, |case| {
                case.accepted
            });
            return Ok(Some(Trial {
                set: Set::HeldOut,
                policy: Arc::clone(&self.parent),
                cases: held_out,
                saved: Vec::new(),
                target,
                held_out: Vec::new(),
            }));
        }
        if parent_saves == changeable.len() {
            return Ok(None);
        }
        let layer = self
            .search
            .candidate(&self.parent.last_layer(), &mut self.rng);
        Ok(Some(Trial {
            set: Set::Practice,
            policy: Arc::new(self.parent.with_last_layer(layer)?),
            cases: changeable,
            saved: Vec::new(),
            target: parent_saves,
            held_out: Vec::new(),
        }))
    }

    /// Acts on a finished trial.
    fn decide(&mut self, trial: Trial) {
        match (trial.set, trial.passed()) {
            (Set::Practice, passed) => {
                self.tries += 1;
                if passed {
                    for (index, saved) in trial.results() {
                        self.cases[Set::Practice as usize][index].parent = Some(saved);
                    }
                    self.search
                        .helped(&self.parent.last_layer(), &trial.policy.last_layer());
                    self.parent = trial.policy;
                }
            }
            (Set::HeldOut, true) => self.trial = Some(self.ordinary_trial(trial)),
            (Set::HeldOut, false) => {}
            (Set::Ordinary, true) => self.accept(trial),
            // It forgot ordinary driving: go back to the current version.
            (Set::Ordinary, false) => self.return_to_accepted(),
        }
    }

    /// The last part of the gate, for a candidate that passed the held-out cases.
    fn ordinary_trial(&self, held_out: Trial) -> Trial {
        let ordinary = &self.cases[Set::Ordinary as usize];
        let changeable = ai_cases(ordinary);
        let now = saves_over(ordinary, &changeable, |case| case.accepted);
        let shipped = saves_over(ordinary, &changeable, |case| case.shipped);
        Trial {
            set: Set::Ordinary,
            held_out: held_out.results(),
            policy: held_out.policy,
            cases: changeable,
            saved: Vec::new(),
            target: now.max(shipped),
        }
    }

    /// Makes a candidate that passed the whole gate the current version.
    fn accept(&mut self, trial: Trial) {
        for (index, saved) in trial.results() {
            self.cases[Set::Ordinary as usize][index].accepted = Some(saved);
        }
        for &(index, saved) in &trial.held_out {
            self.cases[Set::HeldOut as usize][index].accepted = Some(saved);
        }
        for case in &mut self.cases[Set::Practice as usize] {
            case.accepted = case.parent;
        }
        self.accepted = trial.policy;
        self.accepted_count += 1;
        // Writing a loaded policy cannot fail; a failure would only keep the old file.
        self.new_policy = self.accepted.to_json().ok();
    }

    fn return_to_accepted(&mut self) {
        self.parent = Arc::clone(&self.accepted);
        self.gated_saves = 0;
        for case in &mut self.cases[Set::Practice as usize] {
            case.parent = case.accepted;
        }
    }

    /// Drops the trial and the gate's memory, after the cases changed.
    fn restart_judging(&mut self) {
        self.trial = None;
        self.gated_saves = 0;
    }

    fn forget_oldest_moment(&mut self) {
        let (_, side) = self.moments.remove(0);
        // Each side's cases are in the order its moments came, the oldest first, and a
        // moment's cases start with the moment itself.
        let cases = &mut self.cases[side as usize];
        let next_moment = cases
            .iter()
            .skip(1)
            .position(|case| case.start.is_original())
            .map_or(cases.len(), |position| position + 1);
        cases.drain(..next_moment);
    }
}

/// The indices of the cases a different policy could fly differently.
fn ai_cases(cases: &[Case]) -> Vec<usize> {
    (0..cases.len()).filter(|&i| cases[i].uses_ai).collect()
}

/// How many of `indices` were saved by the version `result` picks.
fn saves_over(cases: &[Case], indices: &[usize], result: fn(&Case) -> Option<bool>) -> usize {
    indices
        .iter()
        .filter(|&&i| result(&cases[i]) == Some(true))
        .count()
}

/// The saves of one version over all of `cases`; None until all are flown.
fn saves(cases: &[Case], result: fn(&Case) -> Option<bool>) -> Option<usize> {
    let mut saved = 0;
    for case in cases {
        saved += usize::from(result(case)?);
    }
    Some(saved)
}

fn count(saved: &[bool]) -> usize {
    saved.iter().filter(|&&s| s).count()
}

#[cfg(test)]
mod tests {
    // Test helpers may panic on bad setup; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]
    use super::*;
    use crate::cases::tests::moment_json;

    const SHIPPED: &str = include_str!("../../../models/policy.json");

    /// Practice with a few ordinary starts, so that a test can fly all of them.
    fn practice(seed: u64) -> Practice {
        let ordinary = ordinary_cases().into_iter().take(4).collect();
        Practice::with_ordinary(SHIPPED, SHIPPED, seed, ordinary).unwrap()
    }

    /// Adds moments until both sides of the split have one.
    fn add_moments_to_both_sides(practice: &mut Practice) {
        for height in 0..30 {
            practice
                .add_moment(&moment_json(2.0 + height as f32 * 0.1))
                .unwrap();
            let progress = practice.progress();
            if progress.practised > 0 && progress.held_out > 0 {
                return;
            }
        }
        panic!("thirty moments all fell on one side");
    }

    /// A practice with made-up results: every case was lost by the shipped policy and
    /// every ordinary start saved.
    fn judged_practice() -> Practice {
        let mut practice = practice(0);
        add_moments_to_both_sides(&mut practice);
        for (set, cases) in practice.cases.iter_mut().enumerate() {
            let saved = Some(set == Set::Ordinary as usize);
            for case in cases {
                (case.shipped, case.accepted, case.parent) = (saved, saved, saved);
            }
        }
        practice
    }

    /// A gate trial on `set` that flew every case, saving the first `saves`.
    fn trial(practice: &Practice, set: Set, saves: usize, target: usize) -> Trial {
        let cases = ai_cases(&practice.cases[set as usize]);
        let saved = (0..cases.len()).map(|i| i < saves).collect();
        Trial {
            set,
            policy: Arc::new(Policy::clone(&practice.shipped)),
            cases,
            saved,
            target,
            held_out: Vec::new(),
        }
    }

    #[test]
    fn a_candidate_that_saves_no_more_held_out_cases_is_not_taken() {
        let mut practice = judged_practice();

        let held_out = trial(&practice, Set::HeldOut, 0, 0);
        assert!(held_out.is_decided() && !held_out.passed());
        practice.decide(held_out);

        assert!(practice.trial.is_none());
        assert_eq!(practice.progress().accepted, 0);
    }

    #[test]
    fn a_candidate_that_forgets_an_ordinary_start_is_not_taken() {
        let mut practice = judged_practice();
        let held_out = trial(&practice, Set::HeldOut, 1, 0);
        practice.decide(held_out);
        let target = practice.trial.as_ref().unwrap().target;

        let ordinary = trial(&practice, Set::Ordinary, target - 1, target);
        assert!(!ordinary.passed());
        practice.decide(ordinary);

        assert_eq!(practice.progress().accepted, 0);
        assert!(practice.take_policy().is_none());
    }

    #[test]
    fn a_candidate_that_passes_the_gate_is_given_out_once() {
        let mut practice = judged_practice();
        let held_out = trial(&practice, Set::HeldOut, 1, 0);
        practice.decide(held_out);
        let target = practice.trial.as_ref().unwrap().target;
        let mut ordinary = trial(&practice, Set::Ordinary, target, target);
        ordinary.held_out = practice.trial.as_ref().unwrap().held_out.clone();

        practice.decide(ordinary);

        let progress = practice.progress();
        assert_eq!(progress.accepted, 1);
        assert_eq!(progress.held_out_saves_before, Some(0));
        assert_eq!(progress.held_out_saves_now, Some(1));
        let json = practice.take_policy().unwrap();
        assert_eq!(Policy::from_json(&json).unwrap(), *practice.accepted);
        assert!(practice.take_policy().is_none());
    }

    #[test]
    fn a_step_is_bounded_and_the_same_seed_practises_the_same_way() {
        let (mut first, mut second) = (practice(7), practice(7));
        add_moments_to_both_sides(&mut first);
        add_moments_to_both_sides(&mut second);

        for _ in 0..12 {
            let before = first.episodes_flown();
            first.step().unwrap();
            second.step().unwrap();
            assert!(first.episodes_flown() - before <= EPISODES_PER_STEP);
        }

        assert_eq!(first.progress(), second.progress());
        assert_eq!(first.parent, second.parent);
        assert!(first.progress().held_out_saves_now.is_some());
    }

    #[test]
    fn there_is_nothing_to_do_without_a_moment() {
        let mut practice = practice(0);

        assert!(!practice.step().unwrap());
        assert_eq!(practice.episodes_flown(), 0);
    }

    #[test]
    fn a_refused_moment_names_its_field_and_a_known_one_changes_nothing() {
        let mut practice = practice(0);
        let moon = moment_json(2.0).replace("\"flat\"", "\"moon\"");

        let error = practice.add_moment(&moon).unwrap_err();
        practice.add_moment(&moment_json(2.0)).unwrap();
        let after_one = practice.progress();
        practice.add_moment(&moment_json(2.0)).unwrap();

        assert!(error.to_string().contains("course"), "{error}");
        assert_eq!(practice.progress(), after_one);
        assert_eq!(after_one.practised + after_one.held_out, 1);
    }

    #[test]
    fn past_the_limit_the_oldest_moment_is_forgotten_with_its_copies() {
        let mut practice = practice(0);

        for height in 0..=MAX_MOMENTS {
            practice
                .add_moment(&moment_json(2.0 + height as f32 * 0.05))
                .unwrap();
        }

        let progress = practice.progress();
        assert_eq!(progress.practised + progress.held_out, MAX_MOMENTS);
        let originals: usize = practice.cases[..2]
            .iter()
            .flatten()
            .filter(|case| case.start.is_original())
            .count();
        assert_eq!(originals, MAX_MOMENTS);
    }
}

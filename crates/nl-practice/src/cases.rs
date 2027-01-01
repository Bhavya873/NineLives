//! What practice is judged on: the player's moments, split by id into practice and
//! held-out, each with nudged copies on its own side, and a fixed set of ordinary starts.

use nl_rules::play_moment::PlayMoment;
use nl_rules::scenarios::Stage;
use rand::{RngExt, SeedableRng};
use rand_chacha::ChaCha8Rng;

use crate::pilot::Start;

/// One moment in this many (by id) is held out from practice.
const HELD_OUT_ONE_IN: u64 = 3;
/// Nudged copies of each moment, besides the moment itself.
const NUDGED_COPIES: u64 = 5;
/// How far a copy is nudged, each way per axis: position in m, velocity in m/s, spin in
/// rad/s and each rotation part (about twice as many radians).
const NUDGE_POSITION_M: f32 = 0.25;
const NUDGE_VELOCITY_M_S: f32 = 0.5;
const NUDGE_SPIN_RAD_S: f32 = 0.3;
const NUDGE_ROTATION: f32 = 0.02;

/// Ordinary Stage A and Stage F starts, this many of each.
const ORDINARY_PER_STAGE: u64 = 150;
/// Their first seeds: fixed, and far from the final eval's 0 to 999 and from the seeds
/// used for tuning and trials.
const ORDINARY_A_SEED: u64 = 4_000_000;
const ORDINARY_F_SEED: u64 = 4_100_000;

/// Which side of the split a case is on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Set {
    /// Candidates are chosen on these.
    Practice = 0,
    /// The gate a new version must pass: never used to choose.
    HeldOut = 1,
    /// The guard against forgetting.
    Ordinary = 2,
}

/// One start and whether each version of the policy saved it (None: not flown yet).
#[derive(Debug, Clone)]
pub(crate) struct Case {
    pub(crate) start: Start,
    /// The AI had the nozzles when the shipped policy flew it. If not, every policy
    /// flies it the same way, so it is never flown again.
    pub(crate) uses_ai: bool,
    pub(crate) shipped: Option<bool>,
    /// The current version.
    pub(crate) accepted: Option<bool>,
    /// The version being worked on (practice cases only).
    pub(crate) parent: Option<bool>,
}

impl Case {
    fn new(start: Start) -> Case {
        Case {
            start,
            uses_ai: true,
            shipped: None,
            accepted: None,
            parent: None,
        }
    }
}

/// The side of the split a moment falls on, from its id alone.
pub(crate) fn side_of(moment: &PlayMoment) -> Set {
    if moment.seed() % HELD_OUT_ONE_IN == 0 {
        Set::HeldOut
    } else {
        Set::Practice
    }
}

/// The moment and its nudged copies, as cases.
pub(crate) fn moment_cases(moment: &PlayMoment) -> Vec<Case> {
    let case = |moment: PlayMoment, original: bool| {
        Case::new(Start::Moment {
            moment: Box::new(moment),
            original,
        })
    };
    let mut cases = vec![case(moment.clone(), true)];
    for copy in 1..=NUDGED_COPIES {
        if let Some(nudged) = nudged(moment, copy) {
            cases.push(case(nudged, false));
        }
    }
    cases
}

/// The fixed ordinary starts.
pub(crate) fn ordinary_cases() -> Vec<Case> {
    let mut cases = Vec::new();
    for offset in 0..ORDINARY_PER_STAGE {
        cases.push(Case::new(Start::Ordinary(
            Stage::A,
            ORDINARY_A_SEED + offset,
        )));
        cases.push(Case::new(Start::Ordinary(
            Stage::F,
            ORDINARY_F_SEED + offset,
        )));
    }
    cases
}

/// Copy number `copy` of `moment`, the same every time; None if the nudge takes it
/// outside what a moment may hold.
fn nudged(moment: &PlayMoment, copy: u64) -> Option<PlayMoment> {
    let mut rng = ChaCha8Rng::seed_from_u64(moment.seed());
    rng.set_stream(copy);
    let mut nudged = moment.clone();
    let mut shake = |values: &mut [f32], by: f32| {
        for value in values {
            *value += rng.random_range(-by..=by);
        }
    };
    shake(&mut nudged.position_m, NUDGE_POSITION_M);
    shake(&mut nudged.velocity_m_s, NUDGE_VELOCITY_M_S);
    shake(&mut nudged.spin_rad_s, NUDGE_SPIN_RAD_S);
    shake(&mut nudged.rotation_xyzw, NUDGE_ROTATION);
    let squares: f32 = nudged.rotation_xyzw.iter().map(|part| part * part).sum();
    let length = squares.sqrt();
    for part in &mut nudged.rotation_xyzw {
        *part /= length;
    }
    // Reading it back applies every check a player's moment must pass.
    PlayMoment::from_json(&nudged.to_json()).ok()
}

#[cfg(test)]
pub(crate) mod tests {
    // Test helpers may panic on bad setup; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]
    use nl_rules::provenance::default_physics_hash;

    use super::*;

    /// An upside-down moment `height_m` up on flat ground.
    pub(crate) fn moment_json(height_m: f32) -> String {
        format!(
            r#"{{"v":1,"physics_hash":"{}","course":"flat","mode":"realistic",
            "wind":{{"level":"off","yaw_rad":0.0}},"position_m":[0,{height_m},0],
            "rotation_xyzw":[1,0,0,0],"velocity_m_s":[3,0,0],"spin_rad_s":[1,0,0],
            "air_kg":200}}"#,
            default_physics_hash()
        )
    }

    fn moment(height_m: f32) -> PlayMoment {
        PlayMoment::from_json(&moment_json(height_m)).unwrap()
    }

    fn starts(cases: &[Case]) -> Vec<PlayMoment> {
        cases
            .iter()
            .filter_map(|case| match &case.start {
                Start::Moment { moment, .. } => Some(PlayMoment::clone(moment)),
                Start::Ordinary(..) => None,
            })
            .collect()
    }

    #[test]
    fn a_moment_comes_with_the_same_nudged_copies_every_time() {
        let moment = moment(5.0);

        let cases = moment_cases(&moment);

        assert_eq!(cases.len(), 1 + NUDGED_COPIES as usize);
        assert_eq!(starts(&cases), starts(&moment_cases(&moment)));
        assert_eq!(starts(&cases)[0], moment);
        assert!(cases[0].start.is_original());
        for copy in &starts(&cases)[1..] {
            assert_ne!(*copy, moment);
            assert!((copy.position_m[1] - moment.position_m[1]).abs() <= NUDGE_POSITION_M);
        }
        assert!(cases[1..].iter().all(|case| !case.start.is_original()));
    }

    #[test]
    fn the_split_follows_the_id_and_gives_both_sides() {
        let sides: Vec<Set> = (0..30)
            .map(|step| side_of(&moment(2.0 + step as f32 * 0.1)))
            .collect();

        assert!(sides.contains(&Set::Practice));
        assert!(sides.contains(&Set::HeldOut));
        assert_eq!(side_of(&moment(2.0)), sides[0]);
    }

    #[test]
    fn the_ordinary_starts_stay_clear_of_the_final_eval_seeds() {
        let cases = ordinary_cases();

        assert_eq!(cases.len(), 2 * ORDINARY_PER_STAGE as usize);
        for case in &cases {
            assert!(matches!(case.start, Start::Ordinary(_, seed) if seed >= 1000));
        }
    }
}

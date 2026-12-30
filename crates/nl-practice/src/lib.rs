//! Practice on a player's crashes (docs/contracts/play-moments.md, SPEC §9.14): a copy of
//! the policy practises the moments the player crashed from. Plain, seeded Rust with no
//! clock or browser types. It gave no real gain (`results/practice_gain.json`), so only
//! its tests and the experiment run it. `Practice` is the whole API.

mod cases;
mod learner;
mod pilot;
mod search;

pub use learner::{EPISODES_PER_STEP, Practice, PracticeError, PracticeProgress};
pub use search::Method;

//! Practice in the browser (docs/contracts/play-moments.md, SPEC §9.14): a player's own
//! copy of the policy practises the moments they crashed from. Plain, seeded Rust with no
//! clock or browser types, so the wasm binding and the native experiment run the same
//! learner. `Practice` is the whole API.

mod cases;
mod learner;
mod pilot;
mod search;

pub use learner::{EPISODES_PER_STEP, Practice, PracticeError, PracticeProgress};
pub use search::Method;

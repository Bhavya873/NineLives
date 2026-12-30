//! Practice in the browser (docs/contracts/play-moments.md): the `Practice` class a Web
//! Worker runs. A thin wrapper; the learner is `nl_practice::Practice`.

use wasm_bindgen::prelude::*;

/// A player's practice on their own crashes.
#[wasm_bindgen]
pub struct Practice {
    learner: nl_practice::Practice,
}

#[wasm_bindgen]
impl Practice {
    /// Practice starting from the player's current policy, compared with the shipped one
    /// (both the text of a policy file; the same text twice for a new player). The same
    /// inputs and `seed` practise the same way. Throws if a policy is refused.
    #[wasm_bindgen(constructor)]
    pub fn new(
        shipped_policy_json: &str,
        current_policy_json: &str,
        seed: u64,
    ) -> Result<Practice, JsError> {
        Ok(Practice {
            learner: nl_practice::Practice::new(shipped_policy_json, current_policy_json, seed)?,
        })
    }

    /// Adds a play moment's JSON (`Game.take_crash_moment`). One already added changes
    /// nothing. Throws, naming the field, on a moment it refuses.
    pub fn add_moment(&mut self, json: &str) -> Result<(), JsError> {
        Ok(self.learner.add_moment(json)?)
    }

    /// Flies a few episodes. False when there is nothing left to do until another moment
    /// is added.
    pub fn step(&mut self) -> Result<bool, JsError> {
        Ok(self.learner.step()?)
    }

    /// Where practice stands, as JSON with the fields of
    /// `nl_practice::PracticeProgress`; a count of saves is null until it is known.
    pub fn progress(&self) -> Result<String, JsError> {
        Ok(serde_json::to_string(&self.learner.progress())?)
    }

    /// The text of a newly accepted policy, once, for `Game.load_policy`; undefined if
    /// there is none.
    pub fn take_policy(&mut self) -> Option<String> {
        self.learner.take_policy()
    }
}

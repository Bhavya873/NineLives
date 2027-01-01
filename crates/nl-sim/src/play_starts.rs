//! Play moments as training starts (docs/contracts/play-moments.md, "Training on shared
//! moments"): which episodes begin from a shared moment, and from which one. Both are
//! drawn from the episode's own seed, so a run stays reproducible.

use std::sync::Arc;

use rand::RngExt;

use crate::driving_stages::stream_rng;
use crate::play_moment::PlayMoment;
use nl_rules::modes::ModesConfig;

/// The ChaCha8 stream of the episode seed that decides whether a training episode starts
/// from a play moment, and which.
const PLAY_PICK_RNG_STREAM: u64 = 14;

/// The moments a training environment starts some of its episodes from. Cheap to clone:
/// every environment of a batch shares one list.
#[derive(Debug, Clone)]
pub struct PlayStarts {
    moments: Arc<[PlayMoment]>,
    share: f32,
    modes: ModesConfig,
}

/// Why a list of training starts was refused.
#[derive(Debug, Clone, Copy, PartialEq, thiserror::Error)]
pub enum PlayStartsError {
    /// There is nothing to start from.
    #[error("play moments: the list is empty")]
    NoMoments,
    /// The share is not a fraction of the episodes.
    #[error("play moments: the share must be between 0 and 1, not {0}")]
    BadShare(f32),
}

impl PlayStarts {
    /// `share` (0..=1) of the episodes start from one of `moments`, each replayed in its
    /// own mode, taken from `modes`.
    pub fn new(
        moments: Vec<PlayMoment>,
        share: f32,
        modes: ModesConfig,
    ) -> Result<PlayStarts, PlayStartsError> {
        if moments.is_empty() {
            return Err(PlayStartsError::NoMoments);
        }
        if !(0.0..=1.0).contains(&share) {
            return Err(PlayStartsError::BadShare(share));
        }
        Ok(PlayStarts {
            moments: moments.into(),
            share,
            modes,
        })
    }

    /// The moment the episode with `seed` starts from; None for an ordinary start.
    pub fn pick(&self, seed: u64) -> Option<&PlayMoment> {
        let mut rng = stream_rng(seed, PLAY_PICK_RNG_STREAM);
        if rng.random::<f32>() >= self.share {
            return None;
        }
        self.moments.get(rng.random_range(0..self.moments.len()))
    }

    /// Both presets, for replaying a moment in the mode it happened in.
    pub fn modes(&self) -> &ModesConfig {
        &self.modes
    }
}

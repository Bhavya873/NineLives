//! The search step: a small seeded random change to the policy's last layer, one of
//! three ways. `LastLayer` is the one the game uses; the others are kept so that the
//! experiment (`results/practice_gain.json`) can be run again.

use nl_policy::LastLayer;
use rand::RngExt;
use rand_chacha::ChaCha8Rng;

/// How a candidate is made from the best one so far.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Method {
    /// Noise on every weight and bias of the last layer.
    #[default]
    LastLayer,
    /// Noise on the last layer's biases only: ten numbers, one per nozzle.
    Biases,
    /// `LastLayer`, but a change that helped is added again to the next candidates.
    RepeatWhatWorked,
}

/// The size of a bias change, in action units (the policy's outputs run from -1 to 1).
const BIAS_CHANGE: f32 = 0.05;
/// How much of the last helpful change the next candidate repeats.
const MOMENTUM: f32 = 0.5;

/// The candidates of one method.
pub(crate) struct Search {
    method: Method,
    /// The size of one weight change.
    size: f32,
    /// The last change that helped, for `RepeatWhatWorked`.
    helpful: Option<LastLayer>,
}

impl Search {
    /// A search sized for a layer like `layer`.
    pub(crate) fn new(method: Method, layer: &LastLayer) -> Search {
        Search {
            method,
            size: change_size(layer),
            helpful: None,
        }
    }

    /// The next candidate after `parent`.
    pub(crate) fn candidate(&self, parent: &LastLayer, rng: &mut ChaCha8Rng) -> LastLayer {
        let mut next = parent.clone();
        if self.method == Method::Biases {
            add_noise(&mut next.biases, BIAS_CHANGE, rng);
            return next;
        }
        add_noise(&mut next.weights, self.size, rng);
        add_noise(&mut next.biases, self.size, rng);
        if let Some(helpful) = &self.helpful {
            add_scaled(&mut next.weights, &helpful.weights, MOMENTUM);
            add_scaled(&mut next.biases, &helpful.biases, MOMENTUM);
        }
        next
    }

    /// Notes that `candidate` did better than `parent`.
    pub(crate) fn helped(&mut self, parent: &LastLayer, candidate: &LastLayer) {
        if self.method == Method::RepeatWhatWorked {
            let mut change = candidate.clone();
            add_scaled(&mut change.weights, &parent.weights, -1.0);
            add_scaled(&mut change.biases, &parent.biases, -1.0);
            self.helpful = Some(change);
        }
    }
}

/// The size of a change, as a share of the typical (root mean square) weight.
const CHANGE_SHARE: f32 = 0.05;

/// The size of one weight change for a layer like `layer`.
fn change_size(layer: &LastLayer) -> f32 {
    let squares: f32 = layer.weights.iter().map(|weight| weight * weight).sum();
    CHANGE_SHARE * (squares / layer.weights.len().max(1) as f32).sqrt()
}

/// Adds normal noise of standard deviation `size` to every number.
fn add_noise(numbers: &mut [f32], size: f32, rng: &mut ChaCha8Rng) {
    for number in numbers {
        *number += size * standard_normal(rng);
    }
}

fn add_scaled(numbers: &mut [f32], change: &[f32], scale: f32) {
    for (number, delta) in numbers.iter_mut().zip(change) {
        *number += scale * delta;
    }
}

/// One draw from the standard normal distribution (Box-Muller), with `libm` so that
/// native and wasm draw the same numbers.
fn standard_normal(rng: &mut ChaCha8Rng) -> f32 {
    let radius_draw: f32 = rng.random_range(f32::MIN_POSITIVE..1.0);
    let angle_draw: f32 = rng.random_range(0.0..1.0);
    let radius = (-2.0 * libm::logf(radius_draw)).sqrt();
    radius * libm::cosf(core::f32::consts::TAU * angle_draw)
}

//! Outside forces (`[outside_forces]` in scenarios.toml): wind and sudden shoves on a car
//! MuJoCo moves, one strength for both. `Episode::add_outside_forces` gives them to an
//! episode of any stage. The controller is not told about either.
//!
//! The wind is the Storm level of `[wind]` times the strength, towards a horizontal
//! direction of the episode's own; `cpp/` blows its gusts. A shove is one physics step's
//! push on a point of the body, up to the `[chaos]` sizes of vehicle.toml times the
//! strength. An episode has at most three: one at a drawn time, one in a flip and one
//! just before a touchdown.
//!
//! Each comes from its own ChaCha8 stream of the episode seed, and every value is drawn
//! whatever the strength and switches, so neither moves another draw.

use crate::math::Vector;
use rand::{RngExt, SeedableRng};
use rand_chacha::ChaCha8Rng;
use serde::{Deserialize, Serialize, Serializer};

use crate::chaos::random_direction;
use crate::conventions::PHYSICS_HZ;
use crate::external::Push;
use crate::randomization::WindDraw;
use crate::scenarios::draw;
use crate::vehicle_config::VehicleConfig;

/// The ChaCha8 stream for the wind's direction.
const WIND_DIRECTION_RNG_STREAM: u64 = 17;
/// The ChaCha8 stream for the shoves.
const SHOVE_RNG_STREAM: u64 = 18;

/// The `[outside_forces]` section.
#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OutsideForcesConfig {
    /// 0 is no outside force; 1 is the Storm wind and shoves up to the `[chaos]` sizes.
    /// Everything between scales straight.
    pub strength: f32,
    /// The wind blows (above strength 0).
    pub wind: bool,
    /// The shoves land (above strength 0).
    pub shoves: bool,
    /// A touchdown shove is due when the landing forecast is under a time drawn from 0 to
    /// this, in s.
    pub touchdown_lead_s: f32,
}

impl OutsideForcesConfig {
    /// True if these settings change an episode. With both switched off they still do:
    /// the air is then calm, whatever domain randomization drew.
    pub fn acts(&self) -> bool {
        self.strength > 0.0
    }

    /// The first bad number as (name, rule, value), if any.
    pub fn first_bad_field(&self) -> Option<(&'static str, &'static str, f32)> {
        if !(0.0..=1.0).contains(&self.strength) {
            return Some(("outside_forces.strength", "from 0 to 1", self.strength));
        }
        if !(self.touchdown_lead_s.is_finite() && self.touchdown_lead_s > 0.0) {
            let rule = "a finite number above zero";
            return Some((
                "outside_forces.touchdown_lead_s",
                rule,
                self.touchdown_lead_s,
            ));
        }
        None
    }

    /// The wind of the episode with `seed`: calm with the wind switched off.
    pub fn wind_draw(&self, seed: u64) -> WindDraw {
        let mut rng = stream_rng(seed, WIND_DIRECTION_RNG_STREAM);
        let direction_yaw_rad = rng.random_range(0.0..std::f32::consts::TAU);
        if !self.wind {
            return WindDraw::CALM;
        }
        WindDraw {
            strength: self.strength,
            direction_yaw_rad,
        }
    }
}

/// When a shove is due.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub enum Trigger {
    /// On this physics step from the start.
    #[serde(rename = "at_step")]
    AtStep(u64),
    /// On the first step with nothing touching and the car tilted past this, in rad.
    #[serde(rename = "in_flip_tilt_rad")]
    InFlip(f32),
    /// On the first step with nothing touching, ahead of a landing forecast within this,
    /// in s.
    #[serde(rename = "before_touchdown_s")]
    BeforeTouchdown(f32),
}

/// One push on a point of the body.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct Shove {
    pub trigger: Trigger,
    /// Where it lands, body frame, from the frame's origin.
    #[serde(serialize_with = "as_array")]
    pub point_m: Vector,
    /// Before any shrinking to the angular limit, body frame.
    #[serde(serialize_with = "as_array")]
    pub impulse_n_s: Vector,
    /// The most angular impulse about the centre of mass it may give.
    pub angular_limit_n_m_s: f32,
}

/// A vector as a scenario file writes it: `[x, y, z]`.
fn as_array<S: Serializer>(vector: &Vector, serializer: S) -> Result<S::Ok, S::Error> {
    vector.to_array().serialize(serializer)
}

impl Shove {
    /// The shove on a car whose centre of mass is at `centre_of_mass_m` (body frame).
    fn push(&self, centre_of_mass_m: Vector) -> Push {
        push_at(
            self.point_m - centre_of_mass_m,
            self.impulse_n_s,
            self.angular_limit_n_m_s,
        )
    }
}

/// What a shove's trigger is judged on, as a physics step begins.
#[derive(Debug, Clone, Copy)]
pub struct Moment {
    /// Physics steps since the episode began.
    pub step: u64,
    /// Nothing (wheels, body or roof) is touching.
    pub airborne: bool,
    /// The car's tilt from upright.
    pub tilt_rad: f32,
    /// A contact that began now would count as a landing.
    pub landing_counts: bool,
    /// Where the centre of mass is now, body frame.
    pub centre_of_mass_m: Vector,
}

/// The shoves of one episode that have not landed yet.
#[derive(Debug, Clone, PartialEq)]
pub struct Shoves {
    pending: Vec<Shove>,
}

impl Shoves {
    /// The shoves of a saved scenario.
    pub fn of(shoves: &[Shove]) -> Shoves {
        Shoves {
            pending: shoves.to_vec(),
        }
    }

    /// The shoves that have not landed yet.
    pub fn pending(&self) -> &[Shove] {
        &self.pending
    }

    /// The shoves of the episode with `seed` on `vehicle`: the timed one somewhere in
    /// `time_s`, the flip one at a tilt between the upset and upside-down angles.
    pub fn draw(
        config: &OutsideForcesConfig,
        vehicle: &VehicleConfig,
        time_s: [f32; 2],
        seed: u64,
    ) -> Shoves {
        let mut rng = stream_rng(seed, SHOVE_RNG_STREAM);
        let events = &vehicle.events;
        let tilt_deg = [events.upset_tilt_deg, events.upside_down_tilt_deg];
        let step = (draw(&mut rng, time_s) * PHYSICS_HZ as f32).round() as u64;
        let timed = draw_shove(&mut rng, Trigger::AtStep(step), config.strength, vehicle);
        let tilt_rad = draw(&mut rng, tilt_deg).to_radians();
        let flip = draw_shove(
            &mut rng,
            Trigger::InFlip(tilt_rad),
            config.strength,
            vehicle,
        );
        let lead_s = draw(&mut rng, [0.0, config.touchdown_lead_s]);
        let trigger = Trigger::BeforeTouchdown(lead_s);
        let touchdown = draw_shove(&mut rng, trigger, config.strength, vehicle);
        Shoves {
            pending: vec![timed, flip, touchdown],
        }
    }

    /// The push of the shoves due at `moment`, in the body frame, which are then spent;
    /// None if none is due. `touchdown_in_s` forecasts the landing, and is only asked
    /// while a touchdown shove could be due.
    pub fn take_due(
        &mut self,
        moment: Moment,
        touchdown_in_s: impl Fn() -> Option<f32>,
    ) -> Option<Push> {
        let mut due: Option<Push> = None;
        self.pending.retain(|shove| {
            let lands = match shove.trigger {
                Trigger::AtStep(step) => moment.step >= step,
                Trigger::InFlip(tilt_rad) => moment.airborne && moment.tilt_rad > tilt_rad,
                Trigger::BeforeTouchdown(lead_s) => {
                    moment.airborne
                        && moment.landing_counts
                        && touchdown_in_s().is_some_and(|time_s| time_s <= lead_s)
                }
            };
            if lands {
                due.get_or_insert_default()
                    .add(shove.push(moment.centre_of_mass_m));
            }
            !lands
        });
        due
    }
}

/// A shove with a random point on the body box, a random direction into the body and a
/// random size.
fn draw_shove(
    rng: &mut ChaCha8Rng,
    trigger: Trigger,
    strength: f32,
    vehicle: &VehicleConfig,
) -> Shove {
    let (point_m, outward) = draw_box_point(rng, vehicle.chassis.half_extents_m);
    let mut direction = random_direction(rng);
    if direction.dot(outward) > 0.0 {
        direction = -direction;
    }
    let size = rng.random_range(0.0..=1.0);
    let chaos = &vehicle.chaos;
    Shove {
        trigger,
        point_m,
        impulse_n_s: direction * (size * strength * chaos.max_linear_impulse_n_s),
        angular_limit_n_m_s: strength * chaos.max_angular_impulse_n_m_s,
    }
}

/// The push of `impulse_n_s` applied `arm_m` from the centre of mass, the whole shrunk if
/// needed so that its angular impulse is at most `angular_limit_n_m_s`.
fn push_at(arm_m: Vector, impulse_n_s: Vector, angular_limit_n_m_s: f32) -> Push {
    let angular_n_m_s = arm_m.cross(impulse_n_s);
    let size_n_m_s = angular_n_m_s.length();
    let share = if size_n_m_s > angular_limit_n_m_s {
        angular_limit_n_m_s / size_n_m_s
    } else {
        1.0
    };
    Push {
        impulse_n_s: (impulse_n_s * share).to_array(),
        angular_n_m_s: (angular_n_m_s * share).to_array(),
    }
}

/// A point spread evenly over the surface of a box of half size `half_m` about the body
/// frame's origin, and the outward normal of its face.
fn draw_box_point(rng: &mut ChaCha8Rng, half_m: [f32; 3]) -> (Vector, Vector) {
    let [x, y, z] = half_m;
    let face_areas = [y * z, x * z, x * y];
    let mut pick = rng.random_range(0.0..face_areas.iter().sum::<f32>());
    let mut axis = 0;
    while axis < 2 && pick >= face_areas[axis] {
        pick -= face_areas[axis];
        axis += 1;
    }
    let side: f32 = if rng.random_range(0.0..1.0) < 0.5 {
        1.0
    } else {
        -1.0
    };
    let mut point_m = half_m.map(|half| rng.random_range(-half..=half));
    point_m[axis] = side * half_m[axis];
    let mut outward = [0.0; 3];
    outward[axis] = side;
    (Vector::from_array(point_m), Vector::from_array(outward))
}

fn stream_rng(seed: u64, stream: u64) -> ChaCha8Rng {
    let mut rng = ChaCha8Rng::seed_from_u64(seed);
    rng.set_stream(stream);
    rng
}

#[cfg(test)]
#[path = "outside_forces_tests.rs"]
mod tests;

//! Reads what the car's body and roof touched during a physics step (SPEC §7.9).
//!
//! The crash rules need two facts: did the roof touch anything, and how fast did the
//! body or roof hit something along the contact normal. The impact speed must use the
//! velocity from *before* the step, because the solver has already stopped the car
//! by the time the step ends.

use crate::external::ContactPoint;
use crate::math::{Rotation, Vector};

/// The chassis motion saved just before a physics step.
#[derive(Debug, Clone, Copy)]
pub struct MotionBeforeStep {
    /// Velocity of the centre of mass, world frame.
    pub linear_velocity_m_s: Vector,
    /// Angular velocity, world frame.
    pub angular_velocity_rad_s: Vector,
    /// Centre of mass position, world frame.
    pub centre_of_mass_m: Vector,
}

impl MotionBeforeStep {
    /// Velocity of a point on the body at `point_m` (world coordinates).
    pub fn velocity_at(&self, point_m: Vector) -> Vector {
        let arm_m = point_m - self.centre_of_mass_m;
        self.linear_velocity_m_s + self.angular_velocity_rad_s.cross(arm_m)
    }
}

/// The scrape rule (docs/contracts/crash-scrape.md): which body contacts are a gentle
/// underbody touch and not an impact. All four conditions must hold. The numbers come
/// from `configs/approach.toml` (`ApproachConfig`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ScrapeRule {
    /// The body's half-height, in m (the lower face is this far below the body's centre).
    pub body_half_height_m: f32,
    /// The contact must be this far inside the lower face or lower, in m.
    pub underbody_margin_m: f32,
    /// The contact normal must be within this angle of body down, in rad.
    pub normal_limit_rad: f32,
    /// The normal impact speed must be at most this, in m/s.
    pub max_normal_m_s: f32,
    /// The car's tilt must be under this, in rad.
    pub max_tilt_rad: f32,
}

/// What the body and roof touched this step.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct BodyContacts {
    /// Fastest approach speed into anything, along the contact normal, over the contacts
    /// that are not a Scrape.
    pub impact_speed_m_s: f32,
    /// True if the roof collider touches anything.
    pub roof_touching: bool,
    /// The fastest normal speed of this step's Scrape contacts, in m/s, if any.
    pub scrape_speed_m_s: Option<f32>,
}

/// The car's pose and tilt now, for judging where on the body a contact is.
#[derive(Debug, Clone, Copy)]
pub struct BodyPose {
    /// The chassis position, world frame.
    pub position_m: Vector,
    /// The chassis orientation.
    pub rotation: Rotation,
    /// The angle between the car's up axis and world up, in rad.
    pub tilt_rad: f32,
}

/// A contact point counts as touching when the shapes are this close or overlapping.
/// Rapier also keeps "predicted" points a few centimetres apart; those are ignored.
pub const TOUCH_DISTANCE_M: f32 = 0.005;

impl BodyContacts {
    /// Counts one touching point as a scrape or an impact.
    pub fn add(
        &mut self,
        point: &TouchingPoint,
        is_roof: bool,
        scrape: &ScrapeRule,
        body: &BodyPose,
    ) {
        if !is_roof && is_scrape(point, scrape, body) {
            let fastest = self.scrape_speed_m_s.unwrap_or(0.0);
            self.scrape_speed_m_s = Some(fastest.max(point.approach_m_s));
        } else {
            self.impact_speed_m_s = self.impact_speed_m_s.max(point.approach_m_s);
        }
    }
}

/// What the body and roof touched, from contact points that each carry their normal.
pub fn sampled_body_contacts(
    points: &[ContactPoint],
    before: &MotionBeforeStep,
    scrape: &ScrapeRule,
    body: &BodyPose,
) -> BodyContacts {
    let mut contacts = BodyContacts::default();
    for sampled in points.iter().filter(|p| p.distance_m <= TOUCH_DISTANCE_M) {
        let point_m = Vector::from_array(sampled.position_m);
        let normal = Vector::from_array(sampled.normal);
        let point = TouchingPoint {
            point_m,
            normal,
            approach_m_s: before.velocity_at(point_m).dot(normal).max(0.0),
        };
        contacts.roof_touching |= sampled.roof;
        contacts.add(&point, sampled.roof, scrape, body);
    }
    contacts
}

/// One touching contact point: where it is, which way its normal points (from the car
/// into the other collider) and how fast the car was moving into it.
#[derive(Debug, Clone, Copy)]
pub struct TouchingPoint {
    /// World position.
    pub point_m: Vector,
    /// Unit normal, from the car into the other collider.
    pub normal: Vector,
    /// Speed into the surface along `normal`, in m/s.
    pub approach_m_s: f32,
}

/// True if the contact `point` is a Scrape under `rule` (docs/contracts/crash-scrape.md).
fn is_scrape(point: &TouchingPoint, rule: &ScrapeRule, body: &BodyPose) -> bool {
    let inverse = body.rotation.inverse();
    let point_body_m = inverse * (point.point_m - body.position_m);
    let normal_body = inverse * point.normal;
    is_underbody_scrape(
        point_body_m.to_array(),
        normal_body.to_array(),
        point.approach_m_s,
        body.tilt_rad,
        rule,
    )
}

/// The four scrape conditions on numbers already in the body frame (+Y up). The normal
/// points from the car into the other collider, so an underbody contact has it pointing
/// down the body (-Y).
pub fn is_underbody_scrape(
    point_body_m: [f32; 3],
    normal_body: [f32; 3],
    normal_speed_m_s: f32,
    tilt_rad: f32,
    rule: &ScrapeRule,
) -> bool {
    let underbody = point_body_m[1] < -(rule.body_half_height_m - rule.underbody_margin_m);
    let length = (normal_body[0] * normal_body[0]
        + normal_body[1] * normal_body[1]
        + normal_body[2] * normal_body[2])
        .sqrt()
        .max(1e-6);
    let normal_down_cos = -normal_body[1] / length;
    let normal_points_up = normal_down_cos >= rule.normal_limit_rad.cos();
    let gentle = normal_speed_m_s <= rule.max_normal_m_s;
    let level = tilt_rad < rule.max_tilt_rad;
    underbody && normal_points_up && gentle && level
}

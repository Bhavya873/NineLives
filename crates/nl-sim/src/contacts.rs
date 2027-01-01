//! Reads what the car's body and roof touched during a Rapier step (SPEC §7.9), for the
//! rules in `nl_rules::contacts`.

use rapier3d::prelude::*;

use nl_rules::contacts::{
    BodyContacts, BodyPose, MotionBeforeStep, ScrapeRule, TOUCH_DISTANCE_M, TouchingPoint,
};

/// The chassis motion of `body` now.
pub fn motion_before_step(body: &RigidBody) -> MotionBeforeStep {
    MotionBeforeStep {
        linear_velocity_m_s: body.linvel(),
        angular_velocity_rad_s: body.angvel(),
        centre_of_mass_m: body.center_of_mass(),
    }
}

/// Looks at every touching contact point of the body and roof colliders after a step.
/// Other bodies are treated as still (true for the ground and course pieces).
pub fn read_body_contacts(
    physics: &PhysicsWorld,
    body_collider: ColliderHandle,
    roof_collider: ColliderHandle,
    before: &MotionBeforeStep,
    scrape: &ScrapeRule,
    body: &BodyPose,
) -> BodyContacts {
    let mut contacts = BodyContacts::default();
    for (collider, is_roof) in [(body_collider, false), (roof_collider, true)] {
        for pair in physics.narrow_phase.contact_pairs_with(collider) {
            let points = touching_points(physics, pair, collider, before);
            if !points.is_empty() && is_roof {
                contacts.roof_touching = true;
            }
            for point in points {
                contacts.add(&point, is_roof, scrape, body);
            }
        }
    }
    contacts
}

/// True if `collider` has any touching contact point with anything (SPEC §10's
/// touchdown: the first moment the car meets the ground, wheels or not).
pub fn is_touching(physics: &PhysicsWorld, collider: ColliderHandle) -> bool {
    is_touching_where(physics, collider, |_| true)
}

/// True if `collider` touches a collider whose `user_data` is `user_data` (e.g.
/// `course_build::OBSTACLE_USER_DATA`).
pub fn is_touching_tagged(
    physics: &PhysicsWorld,
    collider: ColliderHandle,
    user_data: u128,
) -> bool {
    is_touching_where(physics, collider, |other| {
        physics.colliders[other].user_data == user_data
    })
}

/// True if `collider` touches (within `TOUCH_DISTANCE_M`) another collider that `wanted`
/// accepts.
fn is_touching_where(
    physics: &PhysicsWorld,
    collider: ColliderHandle,
    wanted: impl Fn(ColliderHandle) -> bool,
) -> bool {
    for pair in physics.narrow_phase.contact_pairs_with(collider) {
        let other = if pair.collider1 == collider {
            pair.collider2
        } else {
            pair.collider1
        };
        if !wanted(other) {
            continue;
        }
        for manifold in pair.manifolds() {
            for point in &manifold.points {
                if point.dist <= TOUCH_DISTANCE_M {
                    return true;
                }
            }
        }
    }
    false
}

/// A contact point on the floor counts as being on its top face above this height, in m
/// (the floor's top is at y = 0).
const FLOOR_TOP_MIN_Y_M: f32 = -0.05;

/// True for the floor: a box that is not an obstacle. Its top is flat, but when the car's
/// bevelled body edge meets it at speed, Rapier's box-box contact can report a normal
/// tipped far from vertical (R2c found 244 such crashes of 1295, with "impact speeds"
/// up to 48 m/s for a car sliding at 50 m/s with its rear edge on the ground). The speed
/// into the floor is the speed along its true normal, straight down.
pub(crate) fn is_flat_floor(collider: &Collider) -> bool {
    collider.shape().shape_type() == ShapeType::Cuboid && collider.user_data == 0
}

/// The touching contact points of `pair`, with the normal flipped to point from our
/// collider into the other one and the speed at which our collider was moving into it
/// (from the motion before the step). Empty if no point is touching.
fn touching_points(
    physics: &PhysicsWorld,
    pair: &ContactPair,
    our_collider: ColliderHandle,
    before: &MotionBeforeStep,
) -> Vec<TouchingPoint> {
    // Rapier's normal points from collider1 to collider2. Flip it if we are collider2,
    // so it always points from our car into the other object.
    let we_are_first = pair.collider1 == our_collider;
    let other = if we_are_first {
        pair.collider2
    } else {
        pair.collider1
    };
    let other_is_floor = is_flat_floor(&physics.colliders[other]);
    let first_collider_pose = physics.colliders[pair.collider1].position();
    let mut points = Vec::new();
    for manifold in pair.manifolds() {
        let reported_normal = if we_are_first {
            manifold.data.normal
        } else {
            -manifold.data.normal
        };
        for point in &manifold.points {
            if point.dist > TOUCH_DISTANCE_M {
                continue;
            }
            let point_m = first_collider_pose * point.local_p1;
            // The floor is flat: whatever the solver reports, the surface under a point on
            // its top pushes straight up (see `is_flat_floor`).
            let normal = if other_is_floor && point_m.y > FLOOR_TOP_MIN_Y_M {
                Vector::NEG_Y
            } else {
                reported_normal
            };
            let approach_m_s = before.velocity_at(point_m).dot(normal).max(0.0);
            points.push(TouchingPoint {
                point_m,
                normal,
                approach_m_s,
            });
        }
    }
    points
}

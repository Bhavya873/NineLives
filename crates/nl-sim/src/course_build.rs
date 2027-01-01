//! Rapier colliders for a course's shapes (`nl_rules::course_build`).

use rapier3d::prelude::*;

use crate::world::rapier_pose;
use nl_rules::course_build::{CourseShape, ShapeGeometry, Surface};

/// Rapier `user_data` on the colliders of obstacles (car rows, bumps, walls), so the
/// sim can tell the chassis hitting one from it touching a ramp or the floor.
pub const OBSTACLE_USER_DATA: u128 = 1;

/// The Rapier collider for a solid shape (None for markings, or for a hull Rapier
/// cannot build, which cannot happen for the hulls built here).
pub fn shape_collider(shape: &CourseShape, friction: f32) -> Option<ColliderBuilder> {
    if !shape.solid {
        return None;
    }
    let builder = geometry_collider(&shape.geometry)?;
    let user_data = if shape.surface == Surface::Obstacle {
        OBSTACLE_USER_DATA
    } else {
        0
    };
    // The floor's contacts go through `floor_hook`, which keeps their normal vertical.
    let hooks = if shape.surface == Surface::Floor {
        ActiveHooks::MODIFY_SOLVER_CONTACTS
    } else {
        ActiveHooks::empty()
    };
    Some(
        builder
            .position(rapier_pose(&shape.pose))
            .friction(shape.friction.unwrap_or(friction))
            .user_data(user_data)
            .active_hooks(hooks),
    )
}

/// The bare collider builder for a shape's geometry (None for a hull or mesh Rapier
/// cannot build).
fn geometry_collider(geometry: &ShapeGeometry) -> Option<ColliderBuilder> {
    let builder = match geometry {
        ShapeGeometry::Box {
            half_extents_m: [x, y, z],
        } => ColliderBuilder::cuboid(*x, *y, *z),
        ShapeGeometry::Hull { points_m } => {
            let points: Vec<Vector> = points_m
                .iter()
                .map(|point| Vector::from_array(*point))
                .collect();
            ColliderBuilder::convex_hull(&points)?
        }
        ShapeGeometry::Mesh {
            points_m,
            triangles,
        } => {
            let points: Vec<Vector> = points_m
                .iter()
                .map(|point| Vector::from_array(*point))
                .collect();
            // Internal-edge fixing keeps contacts on the smooth surface, so the chassis
            // slides over the joints between triangles instead of catching on them.
            let flags = TriMeshFlags::ORIENTED | TriMeshFlags::FIX_INTERNAL_EDGES;
            ColliderBuilder::trimesh_with_flags(points, triangles.clone(), flags).ok()?
        }
    };
    Some(builder)
}

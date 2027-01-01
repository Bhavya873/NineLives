//! Rapier's answers to the ground queries (`nl_rules::ground`): rays cast straight down,
//! passing through the car's own chassis.

use rapier3d::prelude::*;

use crate::course_build::OBSTACLE_USER_DATA;
use nl_rules::ground::{Ground, SurfaceBelow};

pub(crate) struct RapierGround<'a> {
    pub physics: &'a PhysicsWorld,
    pub chassis: RigidBodyHandle,
}

impl RapierGround<'_> {
    fn filter(&self) -> QueryFilter<'_> {
        QueryFilter::default().exclude_rigid_body(self.chassis)
    }
}

impl Ground for RapierGround<'_> {
    fn distance_down_m(&self, start_m: Vector, max_m: f32) -> Option<f32> {
        let ray = Ray::new(start_m, Vector::new(0.0, -1.0, 0.0));
        self.physics
            .cast_ray(&ray, max_m, true, self.filter())
            .map(|(_, distance_m)| distance_m)
    }

    fn surface_below(&self, start_m: Vector, max_m: f32) -> Option<SurfaceBelow> {
        let ray = Ray::new(start_m, Vector::new(0.0, -1.0, 0.0));
        let (handle, hit) =
            self.physics
                .cast_ray_and_get_normal(&ray, max_m, true, self.filter())?;
        Some(SurfaceBelow {
            distance_m: hit.time_of_impact,
            normal: hit.normal,
            on_obstacle: self.physics.colliders[handle].user_data == OBSTACLE_USER_DATA,
        })
    }
}

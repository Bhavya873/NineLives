//! A position and orientation in world coordinates.

use serde::{Deserialize, Serialize};

use crate::math::{Rotation, Vector};

/// Where something is and which way it faces, in world coordinates.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Pose {
    /// Centre position.
    pub position_m: [f32; 3],
    /// Orientation as a quaternion (x, y, z, w), the order three.js uses.
    pub rotation_xyzw: [f32; 4],
}

impl Pose {
    /// Builds a pose from a position vector and rotation quaternion.
    pub fn new(position_m: Vector, rotation: Rotation) -> Pose {
        Pose {
            position_m: position_m.to_array(),
            rotation_xyzw: [rotation.x, rotation.y, rotation.z, rotation.w],
        }
    }

    /// The orientation, normalized.
    pub fn rotation(&self) -> Rotation {
        let [x, y, z, w] = self.rotation_xyzw;
        Rotation::from_xyzw(x, y, z, w).normalize()
    }

    /// A point given in this pose's own frame, in the world frame.
    pub fn transform_point(&self, local_m: Vector) -> Vector {
        self.rotation() * local_m + Vector::from_array(self.position_m)
    }

    /// A world point in this pose's own frame.
    pub fn inverse_transform_point(&self, world_m: Vector) -> Vector {
        let inverse = self.rotation().inverse();
        inverse * world_m + inverse * (-Vector::from_array(self.position_m))
    }
}

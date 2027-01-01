//! The chassis's mass, inertia and centre of mass as Rapier reads them back from a body
//! built with the config's values. Rapier stores inverses and diagonalizes the inertia
//! again (parry's `MassProperties` addition), so the last bits differ from the config's,
//! and PD's throttles with them. PD must fly as it did when it read a Rapier world, so
//! this repeats those steps with the same eigen solver (`glamx`, no engine). It goes
//! when Rapier does (docs/adr/006-rules-without-a-physics-engine.md).

use glamx::MatExt;

use crate::math::{Rotation, Vector};
use crate::vehicle_config::ChassisConfig;

/// What a Rapier body reports for the chassis.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct StoredMass {
    pub mass_kg: f32,
    /// Moments of inertia about the body axes X, Y, Z.
    pub inertia_kg_m2: [f32; 3],
    pub centre_of_mass_m: Vector,
}

/// `chassis`'s mass, moments and centre of mass after Rapier's rounding.
pub fn as_rapier_stores(chassis: &ChassisConfig) -> StoredMass {
    let offset_m = Vector::from_array(chassis.center_of_mass_offset_m);
    // Once when the mass properties are made, once when they are added to the body's.
    let added_mass_kg = inverted(inverted(chassis.dry_mass_kg));
    let centre_of_mass_m = offset_m * added_mass_kg * inverted(added_mass_kg);
    let moments = Vector::from_array(chassis.inertia_kg_m2).map(|m| inverted(inverted(m)));

    // The parallel axis theorem over the rounding error of the centre of mass.
    let shift_m = centre_of_mass_m - offset_m;
    let outer = glam::Mat3::from_cols(
        shift_m * shift_m.x,
        shift_m * shift_m.y,
        shift_m * shift_m.z,
    );
    let shifted = glam::Mat3::from_diagonal(Vector::splat(shift_m.length_squared())) - outer;
    let inertia = glam::Mat3::from_diagonal(moments) + shifted * added_mass_kg;

    let mut eigen = inertia.symmetric_eigen();
    if eigen.eigenvectors.determinant() < 0.0 {
        eigen.eigenvectors.swap_cols(1, 2);
        eigen.eigenvalues.as_mut().swap(1, 2);
    }
    let frame = Rotation::from_mat3(&eigen.eigenvectors).normalize();
    let principal = eigen
        .eigenvalues
        .map(|value| inverted(inverted(value.max(0.0))));
    let body = glam::Mat3::from_quat(frame)
        * glam::Mat3::from_diagonal(principal)
        * glam::Mat3::from_quat(frame.inverse());

    StoredMass {
        mass_kg: inverted(inverted(added_mass_kg)),
        inertia_kg_m2: [body.x_axis.x, body.y_axis.y, body.z_axis.z],
        centre_of_mass_m,
    }
}

/// Rapier's inverse: 1/value, and 0 for 0.
fn inverted(value: f32) -> f32 {
    if value == 0.0 { 0.0 } else { 1.0 / value }
}

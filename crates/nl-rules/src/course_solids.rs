//! What a course puts on the ground of another engine (the MuJoCo batch in `cpp/`,
//! ADR-004), in world coordinates: its solid shapes as boxes and convex hulls, and its
//! slippery patches. The floor is left out: that engine has a ground plane, so a course
//! with holes in its floor is refused.

use crate::math::Vector;

use crate::course::{CourseSpec, PieceSpec};
use crate::course_build::{CourseShape, ShapeGeometry, Surface, build_course_shapes};
use crate::course_mesh::{LoftedMesh, extruded_segments, twisted_prisms};

/// A solid box.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SolidBox {
    /// World position of its centre, in m.
    pub centre_m: [f32; 3],
    /// Half its size along each of its own axes, in m.
    pub half_size_m: [f32; 3],
    /// Unit quaternion (x, y, z, w).
    pub rotation_xyzw: [f32; 4],
}

/// A rectangle of slippery ground, as `PieceSpec::SlipperyPatch`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct GripPatch {
    /// World position of the middle of its near end, in m.
    pub pos_m: [f32; 3],
    /// Heading about +Y, in rad.
    pub yaw_rad: f32,
    pub length_m: f32,
    pub width_m: f32,
    /// The most friction a tyre on it gets.
    pub grip: f32,
}

/// Every solid of a course but its floor, and its slippery patches. Empty on flat ground
/// with other markings only.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct CourseSolids {
    pub boxes: Vec<SolidBox>,
    /// The corners of each convex hull, in m.
    pub hulls: Vec<Vec<[f32; 3]>>,
    pub patches: Vec<GripPatch>,
}

impl CourseSolids {
    pub fn is_empty(&self) -> bool {
        self.boxes.is_empty() && self.hulls.is_empty() && self.patches.is_empty()
    }
}

/// A course piece the other engine cannot be given yet.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
#[error("course piece {index} ({kind}) is not supported in MuJoCo yet")]
pub struct UnsupportedPiece {
    /// Its place in the course's list of pieces.
    pub index: usize,
    pub kind: &'static str,
}

/// The solids and patches of `course`, in the order of its pieces.
pub fn course_solids(course: &CourseSpec) -> Result<CourseSolids, UnsupportedPiece> {
    for (index, piece) in course.pieces.iter().enumerate() {
        if let Some(kind) = unsupported_kind(piece) {
            return Err(UnsupportedPiece { index, kind });
        }
    }
    let mut solids = CourseSolids {
        patches: course.pieces.iter().filter_map(grip_patch).collect(),
        ..CourseSolids::default()
    };
    for shape in build_course_shapes(course) {
        if shape.solid && shape.surface != Surface::Floor {
            add_shape(&mut solids, &shape);
        }
    }
    Ok(solids)
}

fn grip_patch(piece: &PieceSpec) -> Option<GripPatch> {
    let PieceSpec::SlipperyPatch {
        pos,
        yaw,
        length,
        width,
        grip,
    } = *piece
    else {
        return None;
    };
    Some(GripPatch {
        pos_m: pos,
        yaw_rad: yaw.to_radians(),
        length_m: length,
        width_m: width,
        grip,
    })
}

fn unsupported_kind(piece: &PieceSpec) -> Option<&'static str> {
    match piece {
        PieceSpec::Corkscrew { .. } => Some("corkscrew"),
        PieceSpec::HalfLoop { .. } => Some("half loop"),
        PieceSpec::Gap { .. } => Some("gap in the floor"),
        _ => None,
    }
}

fn add_shape(solids: &mut CourseSolids, shape: &CourseShape) {
    let pose = shape.pose;
    let to_world = |point: &[f32; 3]| pose.transform_point(Vector::from_array(*point)).to_array();
    match &shape.geometry {
        ShapeGeometry::Box { half_extents_m } => solids.boxes.push(SolidBox {
            centre_m: shape.pose.position_m,
            half_size_m: *half_extents_m,
            rotation_xyzw: shape.pose.rotation_xyzw,
        }),
        ShapeGeometry::Hull { points_m } => {
            solids.hulls.push(points_m.iter().map(to_world).collect());
        }
        ShapeGeometry::Mesh {
            points_m,
            triangles,
        } => {
            let mesh = LoftedMesh {
                points_m: points_m.clone(),
                triangles: triangles.clone(),
            };
            let to_hull = |corners: &[[f32; 3]]| corners.iter().map(to_world).collect();
            match extruded_segments(&mesh) {
                Some(segments) => solids.hulls.extend(segments.iter().map(|c| to_hull(c))),
                None => solids
                    .hulls
                    .extend(twisted_prisms(&mesh).iter().map(|c| to_hull(c))),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    // Test setup may panic; that is a test failure, not a library bug.
    #![allow(clippy::unwrap_used)]

    use super::*;

    fn course(pieces: &str) -> CourseSpec {
        let text = format!(
            r#"{{"version": 1, "name": "T", "start": {{"pos": [0, 0.7, 0]}},
                "bounds": {{"min": [-10, -20, -20], "max": [200, 50, 20]}},
                "pieces": [{pieces}]}}"#
        );
        CourseSpec::from_json_str(&text).unwrap()
    }

    #[test]
    fn markings_and_the_floor_give_no_solids() {
        let plate = r#"{"type": "kick_plate", "pos": [10, 0, 0], "impulse": [0, 1000, 0],
            "angular": [0, 0, 0]}"#;

        assert!(course_solids(&course(plate)).unwrap().is_empty());
    }

    #[test]
    fn a_slippery_patch_is_given_as_a_patch_and_no_solid() {
        let patch = r#"{"type": "slippery_patch", "pos": [20, 0, 3], "yaw": 90,
            "length": 8, "width": 4, "grip": 0.3}"#;

        let solids = course_solids(&course(patch)).unwrap();

        assert!(solids.boxes.is_empty() && solids.hulls.is_empty() && !solids.is_empty());
        assert_eq!(
            solids.patches,
            [GripPatch {
                pos_m: [20.0, 0.0, 3.0],
                yaw_rad: std::f32::consts::FRAC_PI_2,
                length_m: 8.0,
                width_m: 4.0,
                grip: 0.3,
            }]
        );
    }

    #[test]
    fn a_patch_without_grip_or_width_is_refused_by_field() {
        for (sizes, field) in [
            (r#""width": 4, "grip": 0"#, "`grip`"),
            (r#""width": 0, "grip": 0.3"#, "`width`"),
        ] {
            let text = format!(
                r#"{{"version": 1, "name": "T", "start": {{"pos": [0, 0.7, 0]}},
                    "bounds": {{"min": [-10, -20, -20], "max": [200, 50, 20]}},
                    "pieces": [{{"type": "slippery_patch", "pos": [20, 0, 0], "length": 8,
                        {sizes}}}]}}"#
            );

            let error = CourseSpec::from_json_str(&text).unwrap_err().to_string();

            assert!(
                error.contains("slippery_patch") && error.contains(field),
                "{error}"
            );
        }
    }

    #[test]
    fn a_car_row_gives_one_box_per_car_in_world_coordinates() {
        let row = r#"{"type": "car_row", "pos": [20, 0, 3], "count": 2, "height": 1.2}"#;

        let solids = course_solids(&course(row)).unwrap();

        assert!(solids.hulls.is_empty());
        let centres: Vec<[f32; 3]> = solids.boxes.iter().map(|solid| solid.centre_m).collect();
        assert_eq!(centres, [[22.25, 0.6, 3.0], [27.35, 0.6, 3.0]]);
        assert_eq!(solids.boxes[0].half_size_m, [2.25, 0.6, 0.95]);
    }

    #[test]
    fn a_ramp_gives_hulls_that_join_end_to_end_up_to_its_lip() {
        let ramp = r#"{"type": "ramp", "pos": [30, 0, 0], "length": 12, "width": 10,
            "angle_deg": 18}"#;

        let solids = course_solids(&course(ramp)).unwrap();

        // 18 degrees at no more than 1.2 a segment.
        assert_eq!(solids.hulls.len(), 15);
        let along = |hull: &[[f32; 3]]| {
            let xs = hull.iter().map(|point| point[0]);
            (
                xs.clone().fold(f32::MAX, f32::min),
                xs.fold(f32::MIN, f32::max),
            )
        };
        for (first, second) in solids.hulls.iter().zip(&solids.hulls[1..]) {
            assert!((along(first).1 - along(second).0).abs() < 1e-4);
        }
        assert!((along(&solids.hulls[0]).0 - 30.0).abs() < 1e-4);
        assert!((along(&solids.hulls[14]).1 - 42.0).abs() < 1e-4);
        let top = solids.hulls[14]
            .iter()
            .map(|point| point[1])
            .fold(f32::MIN, f32::max);
        assert!((top - crate::course_build::ramp_lip_height_m(12.0, 18.0)).abs() < 1e-4);
    }

    #[test]
    fn a_kicker_gives_two_prisms_a_segment_up_to_its_raised_edge() {
        let kicker = r#"{"type": "kicker", "pos": [30, 0, 0], "length": 12, "width": 4,
            "angle_deg": 8, "side": "right"}"#;

        let solids = course_solids(&course(kicker)).unwrap();

        // 8 degrees at no more than 1.2 a segment would be 7, two prisms each.
        assert_eq!(solids.hulls.len(), 14);
        let points = solids.hulls.iter().flatten();
        let highest = points.fold(
            [0.0_f32; 3],
            |best, p| if p[1] > best[1] { *p } else { best },
        );
        let lip_m = crate::course_build::ramp_lip_height_m(12.0, 8.0);
        assert!((highest[1] - lip_m).abs() < 1e-4);
        assert!((highest[0] - 42.0).abs() < 1e-4 && (highest[2] - 4.0).abs() < 1e-4);
    }

    #[test]
    fn pieces_the_engine_cannot_take_are_refused_by_name() {
        for (piece, kind) in [
            (
                r#"{"type": "corkscrew", "pos": [30, 0, 0], "length": 15, "width": 4,
                    "angle_deg": 8, "bank_deg": 8, "side": "left"}"#,
                "corkscrew",
            ),
            (
                r#"{"type": "gap", "pos": [30, 0, 0], "length": 8, "pit_depth": 0,
                    "entry_height": 0}"#,
                "gap in the floor",
            ),
        ] {
            let error = course_solids(&course(piece)).unwrap_err();

            assert_eq!(error, UnsupportedPiece { index: 0, kind });
        }
    }
}

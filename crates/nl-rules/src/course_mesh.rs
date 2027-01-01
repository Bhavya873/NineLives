//! Closed triangle meshes for curved course pieces (SPEC §7.11): ramps, kickers and
//! halfpipe walls. Each piece is one mesh lofted between two cross-sections, so its
//! driving surface has no seams for the chassis box to catch on, as separate convex
//! segments had (a car stopped dead on a 22° ramp at 8 m/s). `course_build` builds the
//! sections; `shape_collider` turns the mesh into a Rapier trimesh with internal-edge
//! fixing. An engine that only collides convex shapes takes `extruded_segments` or, for a
//! twisted mesh (a kicker), `twisted_prisms` instead.

/// A closed, outward-facing triangle mesh, in m.
#[derive(Debug, Clone, PartialEq)]
pub struct LoftedMesh {
    /// Corner points.
    pub points_m: Vec<[f32; 3]>,
    /// Triangles as indices into `points_m`, counter-clockwise seen from outside.
    pub triangles: Vec<[u32; 3]>,
}

/// The solid swept from cross-section `start` to cross-section `end`. Each section is a
/// closed polygon of 2·m points: a lower chain of m points, then the matching upper
/// chain in reverse, so point k pairs with point 2m − 1 − k across the section. Both
/// sections must have the same number of points, in the same order. Caps are split
/// into the quads between paired points, so a section need not be convex as long as
/// each of those quads is.
pub fn loft(start: &[[f32; 3]], end: &[[f32; 3]]) -> LoftedMesh {
    let count = start.len();
    let mut points_m = start.to_vec();
    points_m.extend_from_slice(end);
    let mut triangles = Vec::new();
    for k in 0..count {
        let next = (k + 1) % count;
        let [a, b] = [k as u32, next as u32];
        let [a_end, b_end] = [a + count as u32, b + count as u32];
        triangles.push([a, b, b_end]);
        triangles.push([a, b_end, a_end]);
    }
    let half = count / 2;
    for k in 0..half.saturating_sub(1) {
        // The quad between the pairs (k, 2m − 1 − k) and (k + 1, 2m − 2 − k).
        let [low, low_next] = [k as u32, k as u32 + 1];
        let [up, up_next] = [(count - 1 - k) as u32, (count - 2 - k) as u32];
        triangles.push([low, up, low_next]);
        triangles.push([low_next, up, up_next]);
        let shift = count as u32;
        triangles.push([low + shift, low_next + shift, up + shift]);
        triangles.push([low_next + shift, up_next + shift, up + shift]);
    }
    let mut mesh = LoftedMesh {
        points_m,
        triangles,
    };
    face_outward(&mut mesh);
    mesh
}

/// How far a point of the end section may stray from the start section moved straight
/// across and still count as the same shape, in m: `f32` rounding over a few hundred m.
const SAME_SECTION_TOLERANCE_M: f32 = 1e-4;

/// A lofted solid cut into one convex hull for each pair of neighbouring section points,
/// for an engine that would fill in a curved mesh with its convex hull. Each hull is the
/// quad `loft` splits its caps into, swept from one end to the other. None unless the end
/// section is the start section moved straight across, as for a ramp or a halfpipe wall;
/// a twisted loft (a kicker, a corkscrew) has no flat-sided segments.
pub fn extruded_segments(mesh: &LoftedMesh) -> Option<Vec<[[f32; 3]; 8]>> {
    let (start, end) = mesh.points_m.split_at(mesh.points_m.len() / 2);
    let across: [f32; 3] = std::array::from_fn(|axis| end[0][axis] - start[0][axis]);
    let same_shape = start.iter().zip(end).all(|(from, to)| {
        (0..3).all(|axis| (to[axis] - from[axis] - across[axis]).abs() <= SAME_SECTION_TOLERANCE_M)
    });
    if !same_shape {
        return None;
    }
    let count = start.len();
    let segments = (0..(count / 2).saturating_sub(1)).map(|k| {
        let quad = [k, k + 1, count - 2 - k, count - 1 - k];
        std::array::from_fn(|corner| {
            let section = if corner < 4 { start } else { end };
            section[quad[corner % 4]]
        })
    });
    Some(segments.collect())
}

/// A lofted solid cut into convex pieces that keep its twisted top face: for each pair of
/// neighbouring section points, the two triangles `loft` splits that face into, each as a
/// prism down to the lower chain. The lower chain must lie straight under the upper one,
/// as the flat base of a course piece does. One hull per segment would instead stand on
/// the higher diagonal.
pub fn twisted_prisms(mesh: &LoftedMesh) -> Vec<[[f32; 3]; 6]> {
    let (start, end) = mesh.points_m.split_at(mesh.points_m.len() / 2);
    let count = start.len();
    // The top point of profile step `k` and the base point under it, on either section.
    let top = |section: &[[f32; 3]], k: usize| section[count - 1 - k];
    let prism = |corners: [(&[[f32; 3]], usize); 3]| {
        std::array::from_fn(|i| {
            let (section, k) = corners[i % 3];
            if i < 3 { top(section, k) } else { section[k] }
        })
    };
    (0..(count / 2).saturating_sub(1))
        .flat_map(|k| {
            [
                prism([(start, k), (start, k + 1), (end, k)]),
                prism([(start, k + 1), (end, k + 1), (end, k)]),
            ]
        })
        .collect()
}

/// Flips every triangle if the mesh's signed volume is negative, so the faces point
/// out whichever way round the sections were given.
fn face_outward(mesh: &mut LoftedMesh) {
    if signed_volume_m3(mesh) < 0.0 {
        for triangle in &mut mesh.triangles {
            triangle.swap(1, 2);
        }
    }
}

/// The mesh's volume, positive when its triangles face outward, in m³.
pub fn signed_volume_m3(mesh: &LoftedMesh) -> f32 {
    let mut six_volume = 0.0;
    for [i, j, k] in &mesh.triangles {
        let [a, b, c] = [
            mesh.points_m[*i as usize],
            mesh.points_m[*j as usize],
            mesh.points_m[*k as usize],
        ];
        let cross = [
            b[1] * c[2] - b[2] * c[1],
            b[2] * c[0] - b[0] * c[2],
            b[0] * c[1] - b[1] * c[0],
        ];
        six_volume += a[0] * cross[0] + a[1] * cross[1] + a[2] * cross[2];
    }
    six_volume / 6.0
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use super::*;

    /// A unit cube as a loft of two squares (lower chain then upper chain reversed).
    fn cube() -> LoftedMesh {
        let square = |z: f32| [[0.0, 0.0, z], [1.0, 0.0, z], [1.0, 1.0, z], [0.0, 1.0, z]];
        loft(&square(0.0), &square(1.0))
    }

    #[test]
    fn a_lofted_cube_has_unit_volume_facing_out() {
        let mesh = cube();

        assert_eq!(mesh.triangles.len(), 12);
        assert!((signed_volume_m3(&mesh) - 1.0).abs() < 1e-6);
    }

    #[test]
    fn sections_given_the_other_way_round_still_face_out() {
        let square = |z: f32| [[0.0, 0.0, z], [0.0, 1.0, z], [1.0, 1.0, z], [1.0, 0.0, z]];

        let mesh = loft(&square(0.0), &square(1.0));

        assert!((signed_volume_m3(&mesh) - 1.0).abs() < 1e-6);
    }

    #[test]
    fn a_curved_extrusion_is_cut_into_one_hull_for_each_segment() {
        let section = |z: f32| {
            [
                [0.0, -0.2, z],
                [2.0, -0.2, z],
                [4.0, -0.2, z],
                [4.0, 1.0, z],
                [2.0, 0.3, z],
                [0.0, 0.0, z],
            ]
        };

        let hulls = extruded_segments(&loft(&section(0.0), &section(3.0))).expect("extruded");

        assert_eq!(hulls.len(), 2);
        let second_cap = [[2.0, -0.2], [4.0, -0.2], [4.0, 1.0], [2.0, 0.3]];
        for (corner, [x, y]) in second_cap.into_iter().enumerate() {
            assert_eq!(hulls[1][corner], [x, y, 0.0]);
            assert_eq!(hulls[1][corner + 4], [x, y, 3.0]);
        }
    }

    #[test]
    fn a_loft_between_different_sections_is_not_cut() {
        let square =
            |z: f32, top: f32| [[0.0, 0.0, z], [1.0, 0.0, z], [1.0, top, z], [0.0, top, z]];

        let twisted = loft(&square(0.0, 1.0), &square(1.0, 2.0));

        assert_eq!(extruded_segments(&twisted), None);
    }

    /// Flat along z = 0, rising to 0.4 then 1.2 along z = 2, on a base at -0.2.
    fn twisted() -> LoftedMesh {
        let section = |z: f32, heights: [f32; 3]| {
            [
                [0.0, -0.2, z],
                [2.0, -0.2, z],
                [4.0, -0.2, z],
                [4.0, heights[2], z],
                [2.0, heights[1], z],
                [0.0, heights[0], z],
            ]
        };
        loft(&section(0.0, [0.0; 3]), &section(2.0, [0.0, 0.4, 1.2]))
    }

    #[test]
    fn a_twisted_loft_is_cut_into_prisms_that_fill_it_exactly() {
        let mesh = twisted();

        let prisms = twisted_prisms(&mesh);

        assert_eq!(prisms.len(), 4);
        // Each prism's volume: its plan area (2) times the mean of its three heights.
        let volume: f32 = prisms
            .iter()
            .map(|prism| 2.0 * (prism[0][1] + prism[1][1] + prism[2][1] + 0.6) / 3.0)
            .sum();
        assert!((volume - signed_volume_m3(&mesh)).abs() < 1e-5);
    }

    #[test]
    fn a_twisted_prisms_top_is_a_face_of_the_mesh_above_its_own_base() {
        let mesh = twisted();
        let faces: Vec<Vec<[f32; 3]>> = mesh
            .triangles
            .iter()
            .map(|triangle| triangle.map(|i| mesh.points_m[i as usize]).to_vec())
            .collect();

        for prism in twisted_prisms(&mesh) {
            let is_face = faces
                .iter()
                .any(|face| prism[..3].iter().all(|corner| face.contains(corner)));
            assert!(is_face, "{prism:?}");
            for (top, base) in prism[..3].iter().zip(&prism[3..]) {
                assert_eq!([top[0], -0.2, top[2]], *base);
            }
        }
    }

    #[test]
    fn every_edge_is_shared_by_exactly_two_triangles_in_opposite_directions() {
        // A closed, consistently wound surface: each directed edge appears once, and its
        // reverse once, so there are no holes for the car to fall through.
        let section = |z: f32| {
            [
                [0.0, -0.2, z],
                [2.0, -0.2, z],
                [4.0, -0.2, z],
                [4.0, 1.0, z],
                [2.0, 0.3, z],
                [0.0, 0.0, z],
            ]
        };
        let mesh = loft(&section(0.0), &section(3.0));

        let mut edges: BTreeMap<(u32, u32), u32> = BTreeMap::new();
        for [a, b, c] in &mesh.triangles {
            for edge in [(*a, *b), (*b, *c), (*c, *a)] {
                *edges.entry(edge).or_default() += 1;
            }
        }
        for (&(from, to), &uses) in &edges {
            assert_eq!(uses, 1, "edge {from}->{to} used {uses} times");
            assert_eq!(
                edges.get(&(to, from)),
                Some(&1),
                "edge {from}->{to} has no twin"
            );
        }
    }
}

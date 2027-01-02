// Reads a ramp's mesh as `nl_rules::course_mesh::loft` builds it, to find the face a car
// drives on and the edge it leaves from. A loft joins two cross-sections of 2·m points each
// (a lower chain of m points, then the upper chain back to front), so both follow from the
// order of the points and triangles, whatever way the face points.
import { Vector3 } from 'three';

import type { Painted } from './course-paint.ts';

/** How deep the take-off stripe is, back from the edge along the ramp, in m. */
export const STRIPE_DEPTH_M = 1;
/** The width of one black or yellow band, in m; the bands run at 45 degrees. */
const BAND_WIDTH_M = 0.5;
const MIN_PAINT_M2 = 1e-6;
const STRIPE_BLACK = '#15191a';
const STRIPE_YELLOW = '#e6b422';
/** An upper chain that ends this far above the piece's foot has an edge to leave from, in m. */
const MIN_LIP_HEIGHT_M = 0.05;
/** A drop in slope sharper than this is an edge, in radians. Curved pieces bend by at most
 * 1.2 degrees between segments (`MAX_KINK_DEG`). */
const MIN_EDGE_KINK_RAD = (3 * Math.PI) / 180;
/** Rounding of the mesh's `f32` coordinates, in m. */
const FLAT_M = 1e-4;

export interface Loft {
  points: Vector3[];
  triangles: number[][];
  /** The upper chain of each cross-section, in the order it is driven (m points each). */
  upper: [Vector3[], Vector3[]];
  /** The triangles of the driven face are those from `first` up to, not including, `end`. */
  driven: { first: number; end: number };
}

/** Splits a lofted mesh into its parts. Throws, naming `piece`, if it is not a loft. */
export function readLoft(
  mesh: { points_m: number[][]; triangles: number[][] },
  piece: string,
): Loft {
  const m = mesh.points_m.length / 4;
  if (!Number.isInteger(m) || m < 2 || mesh.triangles.length !== 8 * m - 4) {
    throw new Error(
      `ramp-loft.ts: ${piece} is not a lofted ramp ` +
        `(${mesh.points_m.length} points, ${mesh.triangles.length} triangles)`,
    );
  }
  const points = mesh.points_m.map(([x = 0, y = 0, z = 0]) => new Vector3(x, y, z));
  const upperOf = (section: number) =>
    points.slice(section * 2 * m + m, (section + 1) * 2 * m).reverse();
  return {
    points,
    triangles: mesh.triangles,
    upper: [upperOf(0), upperOf(1)],
    driven: { first: 2 * m, end: 4 * m - 2 },
  };
}

/**
 * The places along the upper chain where a car driving up along local +X leaves the piece:
 * a high end, or a sharp drop in slope. Halfpipe walls (which climb sideways), the half
 * loop (which ends going backwards) and catch pits (which end at floor level) have none.
 */
export function takeOffEdges({ upper }: Loft): number[] {
  // A kicker's section on the lane's centre line stays flat, so read the higher one.
  const height = (chain: Vector3[]) => Math.max(...chain.map((point) => point.y));
  const profile = height(upper[0]) > height(upper[1]) ? upper[0] : upper[1];
  const slopeRad = (from: Vector3, to: Vector3) => Math.atan2(to.y - from.y, to.x - from.x);

  return profile.flatMap((point, at) => {
    const before = profile[at - 1];
    if (!before || point.x - before.x <= FLAT_M || point.y - before.y <= FLAT_M) {
      return [];
    }
    const after = profile[at + 1];
    const leaves = after
      ? slopeRad(before, point) - slopeRad(point, after) > MIN_EDGE_KINK_RAD
      : point.y > MIN_LIP_HEIGHT_M;
    return leaves ? [at] : [];
  });
}

/** A corner of the driven face: where it is, how far before the edge and how far across. */
interface Corner {
  position: Vector3;
  beforeM: number;
  acrossM: number;
}

/**
 * The black and yellow bands before every take-off edge, cut out of the mesh's own
 * triangles (a kicker's face is twisted) and lifted `liftM` off them. In the mesh's frame.
 */
export function takeOffStripes(loft: Loft, liftM: number): Painted[] {
  return takeOffEdges(loft).flatMap((edge) => stripeAt(loft, edge, liftM));
}

function stripeAt(loft: Loft, edge: number, liftM: number): Painted[] {
  const m = loft.upper[0].length;
  const lengths = loft.upper.map(lengthsAlong);
  const beforeM = (section: number, at: number) =>
    (lengths[section]?.[edge] ?? 0) - (lengths[section]?.[at] ?? 0);
  const widthM = pointAt(loft.upper[0], edge).distanceTo(pointAt(loft.upper[1], edge));
  const corner = (index: number): Corner => {
    const section = index < 2 * m ? 0 : 1;
    return {
      position: pointAt(loft.points, index),
      beforeM: beforeM(section, 2 * m - 1 - (index % (2 * m))),
      acrossM: section * widthM,
    };
  };

  const painted: Painted[] = [];
  for (let segment = edge - 1; segment >= 0; segment -= 1) {
    if (Math.min(beforeM(0, segment + 1), beforeM(1, segment + 1)) >= STRIPE_DEPTH_M) {
      break;
    }
    // The side quad of the loft that spans this segment of the upper chain, as two triangles.
    const quad = 2 * m - 2 - segment;
    for (const triangle of [loft.triangles[2 * quad], loft.triangles[2 * quad + 1]]) {
      painted.push(...bandsOnTriangle((triangle ?? []).map(corner), liftM));
    }
  }
  return painted;
}

/** The distance along a chain from its first point to each of its points. */
function lengthsAlong(chain: Vector3[]): number[] {
  let total = 0;
  return chain.map((point, at) => {
    total += at === 0 ? 0 : point.distanceTo(pointAt(chain, at - 1));
    return total;
  });
}

function pointAt(points: Vector3[], index: number): Vector3 {
  const point = points[index];
  if (!point) {
    throw new Error(`ramp-loft.ts: the mesh has no point ${index}`);
  }
  return point;
}

/** The parts of one triangle that lie in the stripe, one polygon per band. */
function bandsOnTriangle(corners: Corner[], liftM: number): Painted[] {
  const [a, b, c] = corners.map((corner) => corner.position);
  if (!a || !b || !c) {
    return [];
  }
  const lift = new Vector3().subVectors(b, a).cross(new Vector3().subVectors(c, a));
  lift.setLength(liftM);
  let stripe = clip(corners, (corner) => corner.beforeM);
  stripe = clip(stripe, (corner) => STRIPE_DEPTH_M - corner.beforeM);

  const slant = (corner: Corner) => corner.beforeM + corner.acrossM;
  const slants = stripe.map(slant);
  const painted: Painted[] = [];
  const first = Math.floor(Math.min(...slants) / BAND_WIDTH_M);
  for (let band = first; band * BAND_WIDTH_M < Math.max(...slants); band += 1) {
    let part = clip(stripe, (corner) => slant(corner) - band * BAND_WIDTH_M);
    part = clip(part, (corner) => (band + 1) * BAND_WIDTH_M - slant(corner));
    // A band that only touches the triangle leaves a sliver with no area.
    if (areaM2(part) > MIN_PAINT_M2) {
      painted.push({
        points: part.map((corner) => corner.position.clone().add(lift)),
        colour: band % 2 === 0 ? STRIPE_BLACK : STRIPE_YELLOW,
      });
    }
  }
  return painted;
}

/** The area of a polygon of the driven face, measured before and across the edge. */
function areaM2(polygon: Corner[]): number {
  const twice = polygon.reduce((sum, from, index) => {
    const to = polygon[(index + 1) % polygon.length] ?? from;
    return sum + from.beforeM * to.acrossM - to.beforeM * from.acrossM;
  }, 0);
  return Math.abs(twice) / 2;
}

/** The part of a convex polygon where `inside` is not negative; `inside` is linear across it. */
function clip(polygon: Corner[], inside: (corner: Corner) => number): Corner[] {
  return polygon.flatMap((from, index) => {
    const to = polygon[(index + 1) % polygon.length] ?? from;
    // A corner within rounding of the boundary is on it.
    const [here = 0, there = 0] = [inside(from), inside(to)].map((value) =>
      Math.abs(value) < FLAT_M ? 0 : value,
    );
    const kept = here >= 0 ? [from] : [];
    // A corner on the boundary is kept as it is: cutting there too would repeat it.
    if (here * there >= 0) {
      return kept;
    }
    const share = here / (here - there);
    const mix = (a: number, b: number) => a + share * (b - a);
    return [
      ...kept,
      {
        position: from.position.clone().lerp(to.position, share),
        beforeM: mix(from.beforeM, to.beforeM),
        acrossM: mix(from.acrossM, to.acrossM),
      },
    ];
  });
}

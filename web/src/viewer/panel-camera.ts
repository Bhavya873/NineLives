// The camera of one stage panel (SPEC §11.6). Every panel frames its own cars: the camera
// keeps one viewing direction per arena and takes whatever distance makes the cars' box fill
// the view, at any panel shape. Pure: no three.js, so plain Node can test it.
import type { ArenaKind } from './arena-choice.ts';

export type Vec3 = [number, number, number];

/** An axis-aligned box in world metres. */
export interface Box {
  min: Vec3;
  max: Vec3;
}

/** The vertical field of view of every panel camera, in degrees. */
export const FOV_DEG = 36;
/** How much of the view the framed box may take, side to side and top to bottom. */
const FILL = 0.94;

/** From the point looked at towards the camera: steep over the drop grids, lower over the
 * obstacle arena, and from behind and beside on the courses. */
export const VIEW_DIRECTION: Record<ArenaKind, Vec3> = {
  flat: [0, 0.8, 0.6],
  side: [0, 0.8, 0.6],
  obstacles: [0, 0.68, 0.73],
  driving: [-0.45, 0.5, 0.74],
  flight: [-0.45, 0.5, 0.74],
};

const dot = (a: Vec3, b: Vec3): number => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a: Vec3, b: Vec3): Vec3 => [
  a[1] * b[2] - a[2] * b[1],
  a[2] * b[0] - a[0] * b[2],
  a[0] * b[1] - a[1] * b[0],
];
const unit = (a: Vec3): Vec3 => {
  const length = Math.hypot(...a) || 1;
  return [a[0] / length, a[1] / length, a[2] / length];
};

/** The closest camera, looking along `-direction`, that keeps every corner of `box` inside
 * the middle `FILL` of a view of shape `aspect` (width over height), centred in it. */
export function fitCamera(
  box: Box,
  direction: Vec3,
  aspect: number,
): { position: Vec3; target: Vec3 } {
  const back = unit(direction);
  const right = unit(cross([0, 1, 0], back));
  const up = cross(back, right);
  const centre: Vec3 = [0, 1, 2].map((i) => ((box.min[i] ?? 0) + (box.max[i] ?? 0)) / 2) as Vec3;
  const corners = Array.from({ length: 8 }, (_, n) => {
    const corner: Vec3 = [0, 1, 2].map(
      (i) => (n & (1 << i) ? (box.max[i] ?? 0) : (box.min[i] ?? 0)) - (centre[i] ?? 0),
    ) as Vec3;
    return [dot(corner, right), dot(corner, up), dot(corner, back)] as Vec3;
  });
  const slopeY = Math.tan((FOV_DEG * Math.PI) / 360) * FILL;
  const slopeX = slopeY * aspect;
  // Along one screen axis a corner (side, depth) is in view from distance d, shifted by o,
  // when |side - o| <= slope * (d - depth).
  const reach = (axis: 0 | 1, slope: number) => ({
    high: Math.max(...corners.map((c) => c[axis] + slope * c[2])),
    low: Math.min(...corners.map((c) => c[axis] - slope * c[2])),
  });
  const x = reach(0, slopeX);
  const y = reach(1, slopeY);
  const distance = Math.max((x.high - x.low) / (2 * slopeX), (y.high - y.low) / (2 * slopeY));
  const shiftX = (x.high + x.low) / 2;
  const shiftY = (y.high + y.low) / 2;
  const at = (i: number, along: number): number =>
    (centre[i] ?? 0) + (right[i] ?? 0) * shiftX + (up[i] ?? 0) * shiftY + (back[i] ?? 0) * along;
  return {
    position: [at(0, distance), at(1, distance), at(2, distance)],
    target: [at(0, 0), at(1, 0), at(2, 0)],
  };
}

/** Half a car's length, in m: the room kept around each car's centre. */
export const CAR_RADIUS_M = 2.4;
/** The smallest half width and depth framed, in m, so cars bunched at the start of a round do
 * not fill the screen: on the obstacle arena the obstacles round them stay in view. */
export const MIN_HALF_M: Record<ArenaKind, number> = {
  flat: 5,
  side: 5,
  obstacles: 11,
  driving: 4,
  flight: 4,
};

/** The box around the cars at `points` (x, y, z triples), from the floor up, or null. */
export function carsBox(points: number[], minHalf: number): Box | null {
  if (points.length < 3) {
    return null;
  }
  const min: Vec3 = [Infinity, 0, Infinity];
  const max: Vec3 = [-Infinity, 1.5, -Infinity];
  for (let i = 0; i < points.length; i += 3) {
    for (const axis of [0, 1, 2]) {
      const value = points[i + axis] ?? 0;
      max[axis] = Math.max(max[axis] ?? 0, value + (axis === 1 ? 1 : CAR_RADIUS_M));
      if (axis !== 1) {
        min[axis] = Math.min(min[axis] ?? 0, value - CAR_RADIUS_M);
      }
    }
  }
  for (const axis of [0, 2]) {
    const middle = ((min[axis] ?? 0) + (max[axis] ?? 0)) / 2;
    min[axis] = Math.min(min[axis] ?? 0, middle - minHalf);
    max[axis] = Math.max(max[axis] ?? 0, middle + minHalf);
  }
  return { min, max };
}

/** How fast the framed box follows the cars, per second: quickly when it has to grow to keep
 * them in view, gently when it may close in. */
const GROW_RATE = 8;
const SHRINK_RATE = 2;

/** `from` moved towards `to` over `dtS` seconds. */
export function easeBox(from: Box, to: Box, dtS: number): Box {
  const step = (a: number, b: number, grows: boolean) =>
    a + (b - a) * (1 - Math.exp(-(grows ? GROW_RATE : SHRINK_RATE) * dtS));
  return {
    min: [0, 1, 2].map((i) =>
      step(from.min[i] ?? 0, to.min[i] ?? 0, (to.min[i] ?? 0) < (from.min[i] ?? 0)),
    ) as Vec3,
    max: [0, 1, 2].map((i) =>
      step(from.max[i] ?? 0, to.max[i] ?? 0, (to.max[i] ?? 0) > (from.max[i] ?? 0)),
    ) as Vec3,
  };
}

/** How much farther (as a share) the camera may move for wider row spacing. */
const SPACING_SLACK = 1.03;
const SPACING_STEP_M = 0.25;

/** The widest row spacing, from `minM` to `maxM`, that costs next to no size on screen: in a
 * view taller than the grid the rows move apart instead of leaving bands above and below.
 * `boxFor` gives the framed box at a spacing. */
export function fillingRowSpacing(
  boxFor: (spacingM: number) => Box,
  direction: Vec3,
  aspect: number,
  minM: number,
  maxM: number,
): number {
  const distance = (spacingM: number): number => {
    const { position, target } = fitCamera(boxFor(spacingM), direction, aspect);
    return Math.hypot(...position.map((value, i) => value - (target[i] ?? 0)));
  };
  const nearest = distance(minM) * SPACING_SLACK;
  let spacing = minM;
  while (spacing + SPACING_STEP_M <= maxM && distance(spacing + SPACING_STEP_M) <= nearest) {
    spacing += SPACING_STEP_M;
  }
  return spacing;
}

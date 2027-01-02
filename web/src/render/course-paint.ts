// The paint on a course (SPEC §11.4): take-off stripes on ramps, patterns that tell pads,
// kick plates and the finish apart without colour, and edge lines with distance numbers
// along the main run. All of it is flat, a few millimetres off the surface it is on, merged
// into one mesh; nothing here is solid.
import {
  BufferGeometry,
  Color,
  Float32BufferAttribute,
  Matrix4,
  Mesh,
  MeshStandardMaterial,
  Quaternion,
  Vector3,
} from 'three';

import type { CourseShape } from './course-view.ts';
import { readLoft, takeOffStripes } from './ramp-loft.ts';

/** One flat convex polygon of paint, counter-clockwise seen from the side it faces. */
export interface Painted {
  points: Vector3[];
  colour: string;
}

/** How far paint sits off its surface, in m; the material's depth offset does the rest far
 * away, where the depth buffer cannot tell 5 mm apart. */
const LIFT_M = 0.005;
const WHITE = '#e4e4de';
const DARK = '#15191a';

/** The edge lines run this far either side of the main run: clear of its 16 m wide pads. */
const LINE_OFFSET_M = 9;
const LINE_WIDTH_M = 0.3;
const NUMBER_SPACING_M = 20;
/** The numbers stand just outside the line on the driver's right (+Z). */
const NUMBER_FROM_CENTRE_M = 10;
/** A digit: narrow and long along the road, as it is read at a low angle. */
const DIGIT_WIDTH_M = 1.2;
const DIGIT_LENGTH_M = 3;
const DIGIT_GAP_M = 0.4;
const STROKE_ACROSS_M = 0.3;
const STROKE_ALONG_M = 0.5;

/** The seven strokes of a digit, as [left, right, bottom, top] as the driver reads it. */
const HALF_M = DIGIT_LENGTH_M / 2;
const RIGHT_M = DIGIT_WIDTH_M - STROKE_ACROSS_M;
const MIDDLE_M = HALF_M - STROKE_ALONG_M / 2;
const STROKES = {
  top: [0, DIGIT_WIDTH_M, DIGIT_LENGTH_M - STROKE_ALONG_M, DIGIT_LENGTH_M],
  upperRight: [RIGHT_M, DIGIT_WIDTH_M, HALF_M, DIGIT_LENGTH_M],
  lowerRight: [RIGHT_M, DIGIT_WIDTH_M, 0, HALF_M],
  bottom: [0, DIGIT_WIDTH_M, 0, STROKE_ALONG_M],
  lowerLeft: [0, STROKE_ACROSS_M, 0, HALF_M],
  upperLeft: [0, STROKE_ACROSS_M, HALF_M, DIGIT_LENGTH_M],
  middle: [0, DIGIT_WIDTH_M, MIDDLE_M, MIDDLE_M + STROKE_ALONG_M],
} as const;
const { top, upperRight, lowerRight, bottom, lowerLeft, upperLeft, middle } = STROKES;
const DIGITS = [
  [top, upperRight, lowerRight, bottom, lowerLeft, upperLeft],
  [upperRight, lowerRight],
  [top, upperRight, middle, lowerLeft, bottom],
  [top, upperRight, middle, lowerRight, bottom],
  [upperLeft, middle, upperRight, lowerRight],
  [top, upperLeft, middle, lowerRight, bottom],
  [top, upperLeft, middle, lowerLeft, lowerRight, bottom],
  [top, upperRight, lowerRight],
  [top, upperRight, lowerRight, bottom, lowerLeft, upperLeft, middle],
  [top, upperLeft, upperRight, middle, lowerRight, bottom],
];

/** A landing pad: an outline round its edge and a cross in the middle. */
const PAD_OUTLINE_M = 0.5;
const PAD_CROSS_ARM_M = 3;
const PAD_CROSS_WIDTH_M = 0.9;
/** A kick plate: chevrons side by side, pointing the way the course runs. */
const CHEVRONS = 4;
const CHEVRON_HALF_WIDTH_M = 1.5;
const CHEVRON_TIP_M = 1.4;
const CHEVRON_DEPTH_M = 1.8;
const CHEVRON_STROKE_M = 0.9;
/** The finish: a checked band on the floor just past the line. */
const CHECK_M = 1;
const CHECK_ROWS = 2;

/** A stretch along world X, from and to, in m. */
type Span = [number, number];

/** The ground one floor box covers; floors are never rotated. */
interface FloorArea {
  minX: number;
  maxX: number;
  minZ: number;
  maxZ: number;
}

/** Where a shape's own frame sits in the world. */
export function poseMatrix({ pose }: CourseShape): Matrix4 {
  const [x = 0, y = 0, z = 0] = pose.position_m;
  const [qx = 0, qy = 0, qz = 0, qw = 1] = pose.rotation_xyzw;
  return new Matrix4().compose(
    new Vector3(x, y, z),
    new Quaternion(qx, qy, qz, qw),
    new Vector3(1, 1, 1),
  );
}

/**
 * All the paint of a course as one mesh, or null if it has none. The edge lines and
 * numbers need the course file's JSON, which says where the main run starts.
 */
export function buildMarkings(shapes: CourseShape[], courseJson?: string): Mesh | null {
  const floors = floorAreas(shapes);
  const painted = shapes.flatMap((shape) => paintOnShape(shape, floors));
  if (courseJson !== undefined) {
    painted.push(...paintMainRun(shapes, courseJson, floors));
  }
  if (painted.length === 0) {
    return null;
  }
  const mesh = new Mesh(
    paintGeometry(painted),
    new MeshStandardMaterial({
      vertexColors: true,
      roughness: 0.9,
      polygonOffset: true,
      polygonOffsetFactor: -2,
      polygonOffsetUnits: -2,
    }),
  );
  mesh.name = 'markings';
  mesh.receiveShadow = true;
  return mesh;
}

/** The paint that belongs to one shape, in world coordinates. */
function paintOnShape(shape: CourseShape, floors: FloorArea[]): Painted[] {
  if (shape.surface === 'ramp' && 'mesh' in shape.geometry) {
    const loft = readLoft(shape.geometry.mesh, `course piece ${shape.piece}`);
    return moved(takeOffStripes(loft, LIFT_M), poseMatrix(shape));
  }
  if (!('box' in shape.geometry)) {
    return [];
  }
  const [halfX = 0, halfY = 0, halfZ = 0] = shape.geometry.box.half_extents_m;
  const topM = halfY + LIFT_M;
  if (shape.surface === 'landing_pad') {
    return moved(padPattern(halfX, halfZ, topM), poseMatrix(shape));
  }
  if (shape.surface === 'kick_plate') {
    return moved(chevrons(halfZ, topM), poseMatrix(shape));
  }
  if (shape.surface === 'finish') {
    // The band lies on the floor, which is the bottom of the line's box.
    const band = moved(checks(halfX, halfZ, LIFT_M - halfY), poseMatrix(shape));
    return band.filter((check) => isOnFloor(check, floors));
  }
  return [];
}

function moved(painted: Painted[], matrix: Matrix4): Painted[] {
  for (const { points } of painted) {
    for (const point of points) {
      point.applyMatrix4(matrix);
    }
  }
  return painted;
}

/** A level polygon at height `y` with these (x, z) corners, facing up. */
function flat(corners: [number, number][], y: number, colour: string): Painted {
  const points = corners.map(([x, z]) => new Vector3(x, y, z));
  // Twice the area in the x-z plane: positive when the corners already turn to face up.
  const turn = points.reduce((sum, from, index) => {
    const to = points[(index + 1) % points.length] ?? from;
    return sum + from.z * to.x - from.x * to.z;
  }, 0);
  return { points: turn > 0 ? points : points.reverse(), colour };
}

function rectangle(
  [fromX, toX]: [number, number],
  [fromZ, toZ]: [number, number],
  y: number,
  colour = WHITE,
): Painted {
  const corners: [number, number][] = [
    [fromX, fromZ],
    [fromX, toZ],
    [toX, toZ],
    [toX, fromZ],
  ];
  return flat(corners, y, colour);
}

function padPattern(halfX: number, halfZ: number, y: number): Painted[] {
  const inX = halfX - PAD_OUTLINE_M;
  const inZ = halfZ - PAD_OUTLINE_M;
  const arm = PAD_CROSS_ARM_M;
  const half = PAD_CROSS_WIDTH_M / 2;
  return [
    rectangle([-halfX, -inX], [-halfZ, halfZ], y),
    rectangle([inX, halfX], [-halfZ, halfZ], y),
    rectangle([-inX, inX], [-halfZ, -inZ], y),
    rectangle([-inX, inX], [inZ, halfZ], y),
    rectangle([-arm, arm], [-half, half], y),
    // The two other arms stop at the first, so no paint lies on paint.
    rectangle([-half, half], [-arm, -half], y),
    rectangle([-half, half], [half, arm], y),
  ];
}

function chevrons(halfZ: number, y: number): Painted[] {
  const tailX = CHEVRON_TIP_M - CHEVRON_DEPTH_M;
  return Array.from({ length: CHEVRONS }, (_, index) => {
    const centreZ = ((2 * index + 1) / CHEVRONS - 1) * halfZ;
    return [-1, 1].map((side) => {
      const tailZ = centreZ + side * CHEVRON_HALF_WIDTH_M;
      const arm: [number, number][] = [
        [CHEVRON_TIP_M, centreZ],
        [CHEVRON_TIP_M - CHEVRON_STROKE_M, centreZ],
        [tailX - CHEVRON_STROKE_M, tailZ],
        [tailX, tailZ],
      ];
      return flat(arm, y, WHITE);
    });
  }).flat();
}

function checks(halfX: number, halfZ: number, y: number): Painted[] {
  const columns = Math.floor((2 * halfZ) / CHECK_M);
  return Array.from({ length: CHECK_ROWS * columns }, (_, index) => {
    const row = Math.floor(index / columns);
    const column = index % columns;
    const fromX = halfX + row * CHECK_M;
    const fromZ = -halfZ + column * CHECK_M;
    const colour = (row + column) % 2 === 0 ? DARK : WHITE;
    return rectangle([fromX, fromX + CHECK_M], [fromZ, fromZ + CHECK_M], y, colour);
  });
}

function floorAreas(shapes: CourseShape[]): FloorArea[] {
  return shapes.flatMap((shape) => {
    if (shape.surface !== 'floor' || !('box' in shape.geometry)) {
      return [];
    }
    const [x = 0, , z = 0] = shape.pose.position_m;
    const [halfX = 0, , halfZ = 0] = shape.geometry.box.half_extents_m;
    return [{ minX: x - halfX, maxX: x + halfX, minZ: z - halfZ, maxZ: z + halfZ }];
  });
}

/** Whether every corner of `painted` lies on one floor box, so nothing hangs over a gap. */
function isOnFloor({ points }: Painted, floors: FloorArea[]): boolean {
  return floors.some((floor) =>
    points.every(
      ({ x, z }) => x >= floor.minX && x <= floor.maxX && z >= floor.minZ && z <= floor.maxZ,
    ),
  );
}

/** The course file's fields that place the main run; `Game.load_course` has checked them. */
interface CourseFile {
  start: { pos: number[] };
  pieces: { pos: number[]; yaw?: number }[];
}

/**
 * Edge lines and distance numbers along the main run: from the start along +X to the far
 * end of the last piece that lies on that centre line, facing the same way.
 */
function paintMainRun(shapes: CourseShape[], courseJson: string, floors: FloorArea[]): Painted[] {
  const course = JSON.parse(courseJson) as CourseFile;
  const [startX = 0, , startZ = 0] = course.start.pos;
  const ahead = shapes.filter((shape) => {
    const piece = shape.piece === null ? undefined : course.pieces[shape.piece];
    const [x = 0, , z = 0] = piece?.pos ?? [];
    return piece !== undefined && (piece.yaw ?? 0) === 0 && z === startZ && x >= startX;
  });
  const endX = ahead.reduce((farthest, shape) => Math.max(farthest, farEndX(shape)), startX);

  // The lines stop for the finish's checks: two coats at one height would flicker.
  const finishBands = ahead
    .filter((shape) => shape.surface === 'finish')
    .map((shape): Span => [farEndX(shape), farEndX(shape) + CHECK_ROWS * CHECK_M]);
  const lines = cutOut([startX, endX], finishBands).flatMap((span) =>
    [-1, 1].flatMap((side) => edgeLine(span, startZ + side * LINE_OFFSET_M, floors)),
  );
  const numbers: Painted[] = [];
  for (let at = NUMBER_SPACING_M; startX + at <= endX; at += NUMBER_SPACING_M) {
    const strokes = paintNumber(at, startX + at, startZ + NUMBER_FROM_CENTRE_M);
    // A number with a stroke missing would read as another number, so all or none.
    if (strokes.every((stroke) => isOnFloor(stroke, floors))) {
      numbers.push(...strokes);
    }
  }
  return [...lines, ...numbers];
}

/** The largest world X a shape reaches. */
function farEndX(shape: CourseShape): number {
  const { geometry } = shape;
  const points =
    'box' in geometry
      ? [geometry.box.half_extents_m]
      : 'mesh' in geometry
        ? geometry.mesh.points_m
        : geometry.hull.points_m;
  const localEndX = Math.max(...points.map(([x = 0]) => x));
  return (shape.pose.position_m[0] ?? 0) + localEndX;
}

/** The parts of `whole` outside every one of the `holes`; some may be empty. */
function cutOut(whole: Span, holes: Span[]): Span[] {
  return holes.reduce(
    (spans, [holeFrom, holeTo]) =>
      spans.flatMap(([from, to]): Span[] => [
        [from, Math.min(to, holeFrom)],
        [Math.max(from, holeTo), to],
      ]),
    [whole],
  );
}

/** One painted line along X at `z`, cut where there is no floor under it. */
function edgeLine([fromX, toX]: Span, z: number, floors: FloorArea[]): Painted[] {
  const [nearZ, farZ] = [z - LINE_WIDTH_M / 2, z + LINE_WIDTH_M / 2];
  return floors.flatMap((floor) => {
    const start = Math.max(fromX, floor.minX);
    const end = Math.min(toX, floor.maxX);
    if (end <= start || nearZ < floor.minZ || farZ > floor.maxZ) {
      return [];
    }
    return [rectangle([start, end], [nearZ, farZ], LIFT_M)];
  });
}

/** `value` painted to be read driving along +X, centred on `x`, its left edge at `z`. */
function paintNumber(value: number, x: number, z: number): Painted[] {
  const nearX = x - DIGIT_LENGTH_M / 2;
  return [...String(value)].flatMap((digit, place) => {
    const leftZ = z + place * (DIGIT_WIDTH_M + DIGIT_GAP_M);
    return (DIGITS[Number(digit)] ?? []).map(([left, right, low, high]) =>
      rectangle([nearX + low, nearX + high], [leftZ + left, leftZ + right], LIFT_M),
    );
  });
}

/** One triangle fan per polygon, each vertex in its polygon's colour. */
function paintGeometry(painted: Painted[]): BufferGeometry {
  const positions: number[] = [];
  const colours: number[] = [];
  const colour = new Color();
  for (const { points, colour: hex } of painted) {
    // `Color` turns the hex value into the linear colour a vertex attribute holds.
    colour.set(hex);
    const [first, ...rest] = points;
    rest.slice(1).forEach((third, index) => {
      for (const point of [first, rest[index], third]) {
        positions.push(point?.x ?? 0, point?.y ?? 0, point?.z ?? 0);
        colours.push(colour.r, colour.g, colour.b);
      }
    });
  }
  const geometry = new BufferGeometry();
  geometry.setAttribute('position', new Float32BufferAttribute(positions, 3));
  geometry.setAttribute('color', new Float32BufferAttribute(colours, 3));
  geometry.computeVertexNormals();
  return geometry;
}

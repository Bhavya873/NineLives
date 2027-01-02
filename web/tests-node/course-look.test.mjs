// Unit tests for the look of a course (SPEC §11.4): concrete ramps with marked take-off edges,
// paint that lies flat on what it is painted on, and distance numbers along the main run.
// Needs `npm run wasm` first. Plain Node.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { after, test } from 'node:test';

import { Box3, Color, Triangle, Vector3 } from 'three';

import { buildCourseView } from '../src/render/course-view.ts';
import { STRIPE_DEPTH_M, readLoft, takeOffEdges } from '../src/render/ramp-loft.ts';
import { Game, controllersToml, modesToml, vehicleToml } from './load-wasm.mjs';

// The floor's concrete tile is drawn on a canvas: just enough of a page, without a picture.
const context = {
  fillRect() {},
  createRadialGradient: () => ({ addColorStop() {} }),
  getImageData: () => ({ data: new Uint8ClampedArray(4) }),
  putImageData() {},
};
globalThis.document = { createElement: () => ({ getContext: () => context }) };
after(() => delete globalThis.document);

const MAX_GAP_M = 0.01;
/** A stripe's colour, and the colours of all paint, as the spec gives them. */
const YELLOW = '#e6b422';
const BLACK = '#15191a';

const playgroundJson = readCourse('playground');
const gauntletJson = readCourse('gauntlet');

function readCourse(name) {
  return readFileSync(new URL(`../../courses/${name}.json`, import.meta.url), 'utf8');
}

function shapesOf(courseJson) {
  const game = new Game(vehicleToml, modesToml, controllersToml, 0n);
  return JSON.parse(game.load_course(courseJson));
}

/** A course of these pieces on a floor from x = -20 to 320, 40 m wide. */
function courseJsonOf(pieces) {
  return JSON.stringify({
    version: 1,
    name: 'look',
    start: { pos: [0, 0.7, 0], yaw: 0 },
    bounds: { min: [-20, -20, -20], max: [320, 60, 20] },
    pieces,
  });
}

function drawn(courseJson, { withCourseFile = true } = {}) {
  const shapes = shapesOf(courseJson);
  const group = buildCourseView(JSON.stringify(shapes), withCourseFile ? courseJson : undefined);
  group.updateMatrixWorld(true);
  return { shapes, group, markings: group.getObjectByName('markings') };
}

/** The world-space triangles of a mesh, with the colour of each if it has vertex colours. */
function trianglesOf(mesh) {
  const geometry = mesh.geometry.index ? mesh.geometry.toNonIndexed() : mesh.geometry;
  const positions = geometry.getAttribute('position');
  const colours = geometry.getAttribute('color');
  return Array.from({ length: positions.count / 3 }, (_, index) => {
    const [a, b, c] = [0, 1, 2].map((corner) =>
      new Vector3()
        .fromBufferAttribute(positions, 3 * index + corner)
        .applyMatrix4(mesh.matrixWorld),
    );
    const colour = colours
      ? `#${new Color().fromBufferAttribute(colours, 3 * index).getHexString()}`
      : null;
    return { triangle: new Triangle(a, b, c), colour };
  });
}

/** The upward faces of the course's own pieces and floor, which paint can lie on. */
function surfacesOf(group) {
  return group.children
    .filter((mesh) => mesh.name === '' && mesh.geometry.type !== 'PlaneGeometry')
    .flatMap((mesh) => trianglesOf(mesh).map(({ triangle }) => triangle))
    .filter((triangle) => triangle.getNormal(new Vector3()).y > 0.3);
}

/** Each patch of paint is, all over, within 1 cm of a surface that faces the way it does. */
function assertPaintLiesOnSurfaces(courseJson) {
  const { group, markings } = drawn(courseJson);
  const surfaces = surfacesOf(group).map((triangle) => ({
    triangle,
    normal: triangle.getNormal(new Vector3()),
    near: new Box3().setFromPoints([triangle.a, triangle.b, triangle.c]).expandByScalar(MAX_GAP_M),
  }));
  const closest = new Vector3();
  const sample = new Vector3();
  // Corners, edge middles and inside points: a flat patch over a twisted face sags between.
  const weights = [0, 0.25, 0.5, 0.75, 1].flatMap((u) =>
    [0, 0.25, 0.5, 0.75, 1].filter((v) => u + v <= 1).map((v) => [u, v, 1 - u - v]),
  );
  const facing = new Vector3();
  for (const { triangle } of trianglesOf(markings)) {
    triangle.getNormal(facing);
    for (const [u, v, w] of weights) {
      sample
        .set(0, 0, 0)
        .addScaledVector(triangle.a, u)
        .addScaledVector(triangle.b, v)
        .addScaledVector(triangle.c, w);
      // Only a surface facing the way the paint does can be the one it is painted on.
      let gapM = Infinity;
      for (const surface of surfaces) {
        if (surface.near.containsPoint(sample) && facing.dot(surface.normal) > 0.9) {
          surface.triangle.closestPointToPoint(sample, closest);
          gapM = Math.min(gapM, closest.distanceTo(sample));
        }
      }
      assert.ok(
        gapM > 0.001 && gapM <= MAX_GAP_M,
        `paint at ${sample.toArray()} is ${gapM} m off its surface`,
      );
    }
  }
}

test('all paint on the playground lies within 1 cm of the surface it is on', () => {
  assertPaintLiesOnSurfaces(playgroundJson);
});

test('all paint on the gauntlet, with its finish and catch pit, lies within 1 cm', () => {
  assertPaintLiesOnSurfaces(gauntletJson);
});

test('the pieces are drawn exactly where the course puts them', () => {
  const { shapes, group } = drawn(playgroundJson);
  const pieceTypes = JSON.parse(playgroundJson).pieces.map((piece) => piece.type);
  const plain = shapes.filter((shape) => pieceTypes[shape.piece] !== 'car_row');
  const meshes = group.children.filter((mesh) => mesh.name === '');

  assert.equal(meshes.length, plain.length);
  plain.forEach((shape, index) => {
    const mesh = meshes[index];
    assert.deepEqual(mesh.position.toArray(), shape.pose.position_m);
    assert.deepEqual(mesh.quaternion.toArray(), shape.pose.rotation_xyzw);
    if ('mesh' in shape.geometry) {
      const { points_m, triangles } = shape.geometry.mesh;
      const expected = triangles.flat().flatMap((point) => points_m[point].map(Math.fround));
      assert.deepEqual([...mesh.geometry.getAttribute('position').array], expected);
    }
    if ('box' in shape.geometry) {
      const { width, height, depth } = mesh.geometry.parameters;
      assert.deepEqual(
        [width, height, depth],
        shape.geometry.box.half_extents_m.map((half) => 2 * half),
      );
    }
  });
});

test('every ramp shares one concrete material: light where driven, dark on the sides', () => {
  const { shapes, group } = drawn(courseJsonOf([rampAt(40)]));
  const ramp = group.children[shapes.findIndex((shape) => shape.surface === 'ramp')];
  const colours = trianglesOf(ramp);
  const m = shapes.at(-1).geometry.mesh.points_m.length / 4;

  colours.forEach(({ triangle, colour }, index) => {
    const isDriven = index >= 2 * m && index < 4 * m - 2;
    assert.equal(colour, isDriven ? '#b9bab6' : '#6d7176', `triangle ${index}`);
    if (isDriven) {
      assert.ok(triangle.getNormal(new Vector3()).y > 0.9, 'the driven face looks up');
    }
  });

  const playground = drawn(playgroundJson);
  const materials = new Set(
    playground.group.children
      .filter((mesh) => mesh.geometry.getAttribute('color') && mesh.name === '')
      .map((mesh) => mesh.material),
  );
  assert.equal(materials.size, 1);
});

function rampAt(x, extra = {}) {
  return { type: 'ramp', pos: [x, 0, 0], length: 26.9, width: 10, angle_deg: 14, ...extra };
}

test('ramps, kickers, corkscrews and table tops have a take-off edge; others have none', () => {
  const pieceTypes = JSON.parse(playgroundJson).pieces;
  const seen = new Set();
  for (const shape of shapesOf(playgroundJson).filter((each) => each.surface === 'ramp')) {
    const { type } = pieceTypes[shape.piece];
    const edges = takeOffEdges(readLoft(shape.geometry.mesh, type)).length;
    const expected = ['ramp', 'kicker', 'corkscrew', 'wall'].includes(type) ? 1 : 0;
    assert.equal(edges, expected, `${type} (piece ${shape.piece})`);
    seen.add(type);
  }
  assert.deepEqual([...seen].sort(), [
    'corkscrew',
    'half_loop',
    'halfpipe',
    'kicker',
    'ramp',
    'wall',
  ]);
});

test('a catch pit has no take-off edge', () => {
  const shapes = shapesOf(
    courseJsonOf([{ type: 'gap', pos: [40, 0, 0], length: 30, pit_depth: 2, entry_height: 1 }]),
  );
  const pit = shapes.find((shape) => shape.surface === 'ramp');

  assert.deepEqual(takeOffEdges(readLoft(pit.geometry.mesh, 'gap')), []);
});

test('a table top with a second, higher deck has an edge at the top of each rise', () => {
  const wall = { type: 'wall', pos: [40, 0, 0], height: 2, with_ramp: true, deck_m: 10 };
  const shapes = shapesOf(courseJsonOf([{ ...wall, upper_height: 4 }]));
  const top = shapes.find((shape) => shape.surface === 'ramp');

  // Only where the slope breaks: the S-shaped rise levels off smoothly.
  assert.equal(takeOffEdges(readLoft(top.geometry.mesh, 'wall')).length, 1);
});

test('the stripe is black and yellow over the last metre before the lip', () => {
  const { shapes, markings } = drawn(courseJsonOf([rampAt(40)]), { withCourseFile: false });
  const points = shapes.find((shape) => shape.surface === 'ramp').geometry.mesh.points_m;
  const lipX = 40 + Math.max(...points.map(([x]) => x));
  const stripe = trianglesOf(markings);

  assert.deepEqual([...new Set(stripe.map(({ colour }) => colour))].sort(), [BLACK, YELLOW]);
  const box = new Box3().setFromPoints(
    stripe.flatMap(({ triangle }) => [triangle.a, triangle.b, triangle.c]),
  );
  // Measured along the slope, so a little less than 1 m along the ground.
  assert.ok(box.min.x > lipX - STRIPE_DEPTH_M - 0.01 && box.min.x < lipX - 0.9, `${box.min.x}`);
  assert.ok(Math.abs(box.max.x - lipX) < 0.01, `${box.max.x}`);
  assert.ok(Math.abs(box.min.z + 5) < 0.01 && Math.abs(box.max.z - 5) < 0.01);
});

test('a mesh that is not a loft is refused by name', () => {
  const mesh = { points_m: [[0, 0, 0]], triangles: [[0, 0, 0]] };

  assert.throws(() => readLoft(mesh, 'course piece 7'), /course piece 7 is not a lofted ramp/);
});

/** Where along X the numbers right of the main run stand, and what each piece of line covers.
 * A line is a long quad, so its corners alone would not show whether it crosses a hole. */
function mainRunPaint(markings) {
  const triangles = trianglesOf(markings).map(({ triangle }) => [
    triangle.a,
    triangle.b,
    triangle.c,
  ]);
  const numberXs = triangles
    .flat()
    .filter((p) => p.z >= 9.9 && p.z <= 15 && p.y < 0.01)
    .map((p) => p.x);
  const numbers = [...new Set(numberXs.map((x) => Math.round(x / 20) * 20))].sort((a, b) => a - b);
  const isLineEdge = (p) => Math.abs(Math.abs(Math.abs(p.z) - 9) - 0.15) < 0.01 && p.y < 0.01;
  const lines = triangles
    .filter((corners) => corners.every(isLineEdge))
    .map((corners) => new Box3().setFromPoints(corners));
  assert.ok(lines.length > 0, 'no edge lines');
  return { numbers, lines };
}

/** No piece of line reaches into the stretch from `fromX` to `toX`. */
function assertNoLineBetween(lines, fromX, toX) {
  for (const { min, max } of lines) {
    assert.ok(max.x <= fromX + 0.001 || min.x >= toX - 0.001, `a line covers ${min.x} to ${max.x}`);
  }
}

test('distance numbers stand every 20 m from the start, along the playground main run', () => {
  const { numbers, lines } = mainRunPaint(drawn(playgroundJson).markings);

  assert.deepEqual(
    numbers,
    Array.from({ length: 25 }, (_, index) => 20 * (index + 1)),
  );
  assert.ok(Math.abs(Math.min(...lines.map((line) => line.min.x))) < 0.01);
  // The far end of the last piece on the centre line: the landing pad at 485 m.
  assert.ok(Math.abs(Math.max(...lines.map((line) => line.max.x)) - 505) < 0.01);
});

test('no line or number hangs over a gap', () => {
  const course = courseJsonOf([
    { type: 'gap', pos: [38, 0, 0], length: 24, pit_depth: 0 },
    { type: 'landing_pad', pos: [100, 0, 0] },
  ]);
  const { numbers, lines } = mainRunPaint(drawn(course).markings);

  assert.deepEqual(numbers, [20, 80, 100, 120]);
  assertNoLineBetween(lines, 38, 62);
});

test('the edge lines stop for the checked band past the finish', () => {
  const course = courseJsonOf([{ type: 'finish', pos: [100, 0, 0] }, rampAt(140)]);

  assertNoLineBetween(mainRunPaint(drawn(course).markings).lines, 100.5, 102.5);
});

test('without the course file there are no lines or numbers, only the pieces own paint', () => {
  const course = courseJsonOf([{ type: 'checkpoint', pos: [40, 0, 0] }]);

  assert.equal(drawn(course, { withCourseFile: false }).markings, undefined);
  assert.ok(drawn(course).markings);
});

test('pads, kick plates and the finish carry paint of their own; checkpoints stay plain', () => {
  const kickPlate = { type: 'kick_plate', impulse: [0, 4000, 0], angular: [0, 0, 0] };
  const painted = (piece) => {
    const { markings } = drawn(courseJsonOf([{ ...piece, pos: [40, 0, 0] }]), {
      withCourseFile: false,
    });
    return markings ? trianglesOf(markings) : [];
  };

  assert.ok(painted({ type: 'landing_pad' }).length > 0);
  assert.ok(painted(kickPlate).length > 0);
  assert.equal(painted({ type: 'checkpoint' }).length, 0);
  const finish = painted({ type: 'finish' });
  assert.deepEqual([...new Set(finish.map(({ colour }) => colour))].sort(), [BLACK, '#e4e4de']);
});

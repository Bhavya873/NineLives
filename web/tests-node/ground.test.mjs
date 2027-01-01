// Unit tests for the shared ground (SPEC §11.4): the concrete tile is the same size on every
// surface, and freeing a course leaves the shared material alone. Plain Node: the picture
// itself needs a page.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { BoxGeometry, Group, Mesh, MeshStandardMaterial, PlaneGeometry } from 'three';

import { disposeCourseView } from '../src/render/course-view.ts';
import { GROUND_TILE_M, groundMaterial, mapByMetres } from '../src/render/ground.ts';

/** The texture coordinates, in metres, of the vertices facing along `axis`, as [u, v] ranges. */
function spansM(geometry, axis) {
  const normals = geometry.getAttribute('normal').array;
  const uvs = geometry.getAttribute('uv');
  const facing = [...Array(uvs.count).keys()].filter((i) => normals[3 * i + axis] > 0.5);
  const range = (values) => [Math.min(...values), Math.max(...values)];
  return [
    range(facing.map((i) => uvs.getX(i) * GROUND_TILE_M)),
    range(facing.map((i) => uvs.getY(i) * GROUND_TILE_M)),
  ];
}

function assertSpans(actual, expected) {
  actual.flat().forEach((value, index) => {
    assert.ok(Math.abs(value - expected.flat()[index]) < 1e-3, `${actual} is not ${expected}`);
  });
}

test('every face of a floor box takes the tile at its size in metres', () => {
  const box = new BoxGeometry(60, 2, 40);

  mapByMetres(box);

  assertSpans(spansM(box, 0), [
    [-20, 20],
    [-1, 1],
  ]);
  assertSpans(spansM(box, 1), [
    [-30, 30],
    [-20, 20],
  ]);
  assertSpans(spansM(box, 2), [
    [-30, 30],
    [-1, 1],
  ]);
});

test('floors side by side continue each other, so joints line up', () => {
  const near = new BoxGeometry(10, 1, 10);
  const far = new BoxGeometry(20, 1, 10);

  mapByMetres(near, { x: 5, y: -0.5, z: 0 });
  mapByMetres(far, { x: 20, y: -0.5, z: 0 });

  assert.deepEqual(spansM(near, 1)[0], [0, 10]);
  assert.deepEqual(spansM(far, 1)[0], [10, 30]);
});

test('the endless ground repeats the tile once per tile of ground', () => {
  const plane = new PlaneGeometry(4000, 4000);

  mapByMetres(plane);

  assertSpans(spansM(plane, 2), [
    [-2000, 2000],
    [-2000, 2000],
  ]);
});

/** Just enough of a page for the ground to draw its tile on, without making a picture. */
function standInPage() {
  const context = {
    fillRect() {},
    createRadialGradient: () => ({ addColorStop() {} }),
    getImageData: () => ({ data: new Uint8ClampedArray(4) }),
    putImageData() {},
  };
  return { createElement: () => ({ getContext: () => context }) };
}

test('freeing a course frees its own materials and keeps the shared ground', (t) => {
  globalThis.document = standInPage();
  t.after(() => delete globalThis.document);
  const freed = [];
  const watched = (name, material) => {
    material.addEventListener('dispose', () => freed.push(name));
    return material;
  };
  const group = new Group();
  group.add(new Mesh(new BoxGeometry(), watched('ground', groundMaterial())));
  group.add(new Mesh(new BoxGeometry(), watched('ramp', new MeshStandardMaterial())));

  disposeCourseView(group);

  assert.deepEqual(freed, ['ramp']);
});

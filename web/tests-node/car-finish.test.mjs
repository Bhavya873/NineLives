// Unit tests for the car's paint and glass (SPEC §11.4): glossy only where a caller asks, and
// the views with many cars keep a plain material in the same colours. Plain Node.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { MeshPhysicalMaterial, Scene } from 'three';

import { buildCarBody, glossyGlass, glossyPaint } from '../src/render/car-mesh.ts';
import { createCrowdView } from '../src/viewer/crowd-view.ts';
import { createGridCars } from '../src/viewer/grid-cars.ts';

const PAINT = 'd8441c';
const GLASS = '14191d';

function assertPlainCar(materials) {
  assert.ok(materials.every((material) => !(material instanceof MeshPhysicalMaterial)));
  const colours = new Set(materials.map((material) => material.color.getHexString()));
  assert.ok(colours.has(PAINT), 'the paint colour');
  assert.ok(colours.has(GLASS), 'the glass colour');
}

test('the glossy paint and glass are lacquered, smooth-shaded and in the spec colours', () => {
  assert.equal(glossyPaint.color.getHexString(), PAINT);
  assert.equal(glossyPaint.roughness, 0.42);
  assert.equal(glossyGlass.color.getHexString(), GLASS);
  assert.equal(glossyGlass.roughness, 0.08);
  for (const material of [glossyPaint, glossyGlass]) {
    assert.equal(material.clearcoat, 1);
    assert.equal(material.flatShading, false);
  }
});

test('a car body is plain unless it is given a finish', () => {
  const plain = buildCarBody();
  const glossy = buildCarBody({ paint: glossyPaint, glass: glossyGlass });

  assertPlainCar(plain.children.map((mesh) => mesh.material));
  assert.equal(glossy.children[0].material, glossyPaint);
  assert.equal(glossy.children[1].material, glossyGlass);
});

test("the training viewer's crowd keeps the plain material", () => {
  const scene = new Scene();

  createCrowdView(scene, [], 0, 4);

  assertPlainCar(scene.children.map((mesh) => mesh.material));
});

test('the crowd view keeps the plain material', () => {
  const scene = new Scene();
  const sample = {
    drops: [{ poses: [0, 1, 0, 0, 0, 0, 1], outcome: 'landed' }],
    wheel_mounts: [[0, 0, 0, 0, 0, 0, 1]],
  };

  const cars = createGridCars(scene, sample, 1);

  assertPlainCar(cars.body.map((part) => part.mesh.material));
});

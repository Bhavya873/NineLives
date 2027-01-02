// Unit tests for the car's paint and glass (SPEC §11.4): glossy only in the game's full car,
// while the views with many cars keep a plain material in the same colours. Plain Node.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { MeshPhysicalMaterial, Scene } from 'three';

import { carMaterials, glossyGlass, glossyPaint } from '../src/render/car-mesh.ts';
import { fitCarModel } from '../src/render/car-model.ts';
import { createCrowdView } from '../src/viewer/crowd-view.ts';
import { createGridCars } from '../src/viewer/grid-cars.ts';
import { carScene, carSize } from './load-car.mjs';

const PAINT = 'd8441c';
const GLASS = '14191d';

const lightCar = async () => fitCarModel(await carScene('light'), carSize(), 'light');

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

test('the full car is lacquered and the light car plain', () => {
  assert.equal(carMaterials('full').paint, glossyPaint);
  assert.equal(carMaterials('full').glass, glossyGlass);
  assertPlainCar([carMaterials('light').paint, carMaterials('light').glass]);
});

test("the training viewer's crowd keeps the plain material", async () => {
  const scene = new Scene();

  createCrowdView(scene, [], 0, 4, await lightCar());

  assertPlainCar(scene.children.map((mesh) => mesh.material));
});

test('the crowd view keeps the plain material', async () => {
  const scene = new Scene();
  const sample = {
    drops: [{ poses: [0, 1, 0, 0, 0, 0, 1], outcome: 'landed' }],
    wheel_mounts: Array.from({ length: 4 }, () => [0, 0, 0, 0, 0, 0, 1]),
  };

  const cars = createGridCars(scene, sample, 1, await lightCar());

  assertPlainCar(cars.body.map((part) => part.shared.material));
});

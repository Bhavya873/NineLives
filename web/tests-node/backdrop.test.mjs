// Unit tests for the sky (SPEC §11.4): the dome meets the fog at the horizon, and the plain
// light that stands in for it has the colour the dome would give flat ground. Plain Node.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { Color } from 'three';

import { BACKDROP_HORIZON, buildBackdropDome, skyFillColour } from '../src/render/backdrop.ts';

/** The dome's vertices as height above the horizon (0..1) and colour. */
function domeVertices() {
  const { geometry } = buildBackdropDome();
  const positions = geometry.getAttribute('position');
  const colours = geometry.getAttribute('color');
  const radius = geometry.parameters.radius;
  return [...Array(positions.count).keys()].map((index) => ({
    height: positions.getY(index) / radius,
    colour: new Color().fromBufferAttribute(colours, index),
  }));
}

test('the dome is exactly the fog colour at and below the horizon', () => {
  const horizon = new Color(BACKDROP_HORIZON);

  const low = domeVertices().filter((vertex) => vertex.height < 1e-6);

  assert.ok(low.length > 0);
  for (const { colour } of low) {
    assert.ok(Math.abs(colour.r - horizon.r) < 1e-6 && Math.abs(colour.b - horizon.b) < 1e-6);
  }
});

test('the plain sky light is the average of the dome as flat ground sees it', () => {
  // A surface facing up weights the sky at height h by 2h; sum that over thin slices.
  const heights = [...new Set(domeVertices().map((vertex) => Math.max(0, vertex.height)))];
  const zenith = domeVertices().find((vertex) => vertex.height === Math.max(...heights)).colour;
  const horizon = new Color(BACKDROP_HORIZON);
  // The dome's own curve, read off one of its rings.
  const ring = domeVertices().find((vertex) => vertex.height > 0.4 && vertex.height < 0.8);
  const curve =
    Math.log((ring.colour.r - horizon.r) / (zenith.r - horizon.r)) / Math.log(ring.height);
  const slices = 10_000;
  let share = 0;
  for (let slice = 0; slice < slices; slice += 1) {
    const height = (slice + 0.5) / slices;
    share += (height ** curve * 2 * height) / slices;
  }

  const fill = skyFillColour();

  assert.ok(Math.abs(fill.r - (horizon.r + (zenith.r - horizon.r) * share)) < 1e-3);
  assert.ok(Math.abs(fill.b - (horizon.b + (zenith.b - horizon.b) * share)) < 1e-3);
});

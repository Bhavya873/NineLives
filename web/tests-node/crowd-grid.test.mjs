// The crowd grid view's maths and its committed sample of drops.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { HOLD_S, cellCentre, frameAt } from '../src/viewer/grid-playback.ts';
import { policyJson } from './load-wasm.mjs';

const sample = JSON.parse(
  readFileSync(new URL('../public/crowd/sample.json', import.meta.url), 'utf8'),
);

test('the cells of a grid are centred and do not repeat', () => {
  const cells = Array.from({ length: 256 }, (_, car) => cellCentre(car, 256, 16, 7));

  assert.equal(new Set(cells.map(String)).size, 256);
  assert.equal(
    cells.reduce((sum, [x]) => sum + x, 0),
    0,
  );
});

test('a car flies its drop, holds the last frame, then starts again', () => {
  const flying = frameAt(0, 31, 15, 1);
  const held = frameAt(0, 31, 15, 2 + HOLD_S / 2);
  const again = frameAt(0, 31, 15, 2 + HOLD_S + 0.01);

  assert.deepEqual(flying, { frame: 15, blend: 0, ended: false });
  assert.deepEqual(held, { frame: 30, blend: 0, ended: true });
  assert.equal(again.frame, 0);
});

test('the sample was recorded with the shipped policy', () => {
  const shipped = createHash('sha256').update(policyJson).digest('hex');

  assert.equal(sample.policy_sha256, shipped, 'rerun node scripts/make-crowd-sample.mjs');
  assert.ok(sample.drops.every((drop) => drop.poses.length % 7 === 0));
  assert.equal(sample.wheel_mounts.length, 4);
});

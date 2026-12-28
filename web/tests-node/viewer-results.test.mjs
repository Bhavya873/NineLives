// The viewer shows a few numbers that are not in curve.json. Each is a copy of a committed
// results file; this reads the files and checks the copies. Plain Node.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import {
  AUTOPILOT,
  AUTOPILOT_SOURCE,
  OBSTACLE_DROPS,
  OBSTACLE_LANDED,
  OBSTACLE_SOURCE,
  changeText,
  percentText,
  withObstacles,
} from '../src/viewer/results.ts';

const read = (path) => JSON.parse(readFileSync(new URL(`../../${path}`, import.meta.url), 'utf8'));
const curve = read('web/public/checkpoints/flight-r5/curve.json');

test('the obstacle arena numbers are the recorded ones, for these checkpoints', () => {
  const file = read(OBSTACLE_SOURCE);
  assert.equal(file.physics_hash, curve.physics_hash);
  assert.equal(file.cars, OBSTACLE_DROPS);
  assert.deepEqual(
    OBSTACLE_LANDED,
    Object.fromEntries(file.checkpoints.map((c) => [c.policy_hash, c.stages.arena.landed])),
  );
  const merged = withObstacles(curve);
  assert.ok(merged.checkpoints.every((c) => c.stages.arena !== undefined));
});

test('the autopilot comparison is the recorded one', () => {
  const file = read(AUTOPILOT_SOURCE);
  for (const [stage, rates] of Object.entries(AUTOPILOT)) {
    const rate = (who) =>
      Number(file.widened[`${who}_${stage}_realistic`].summary.success_rate.toFixed(3));
    assert.deepEqual(rates, { alone: rate('pd'), withAi: rate('hybrid') }, stage);
  }
});

test('rates and changes read as plain words', () => {
  assert.equal(percentText(0.995), '99.5%');
  assert.equal(percentText(0.59), '59%');
  assert.equal(changeText(0.59, 0.64), 'Training added 5 points.');
  assert.equal(changeText(0.995, 0.995), 'No change with training.');
  assert.equal(changeText(0.64, 0.63), 'Training lost 1 point.');
});

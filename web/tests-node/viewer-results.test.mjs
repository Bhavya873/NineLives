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
  beyondChance,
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

test('the released model is none of the eight checkpoints shown', () => {
  const released = read(AUTOPILOT_SOURCE).widened_meta.policy_hash[0];
  assert.ok(curve.checkpoints.every((c) => c.policy_hash !== released));
});

test('a gap counts only beyond 1.96 standard errors of the difference', () => {
  // At 50% over 200 drops one standard error of the difference is 5 points.
  assert.equal(beyondChance(0.45, 0.55, 200), true);
  assert.equal(beyondChance(0.455, 0.545, 200), false);
  assert.equal(beyondChance(0.488, 0.66, 1000), true);
  assert.equal(beyondChance(1, 1, 200), false);
});

test('changes are stated as differences, with chance said plainly', () => {
  assert.equal(percentText(0.995), '99.5%');
  const chance = ' Small enough to be chance.';
  assert.equal(changeText(0.785, 0.815, 200, '2M'), `3 points higher than at 2M.${chance}`);
  assert.equal(changeText(0.5, 0.7, 200, '2M'), '20 points higher than at 2M.');
  assert.equal(changeText(0.64, 0.63, 200, '2M'), `1 point lower than at 2M.${chance}`);
  assert.equal(changeText(37 / 64, 40 / 64, 64, '2M', true), `3 more cars of 64.${chance}`);
  assert.equal(changeText(0.995, 0.995, 200, '2M'), 'Same as at 2M.');
});

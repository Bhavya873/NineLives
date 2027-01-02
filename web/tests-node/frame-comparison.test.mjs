// Unit tests for how frame times of two builds are compared. Plain Node.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { framesVerdict } from '../bench/limits.ts';
import { compareRuns, costliestPart } from '../scripts/frame-comparison.mjs';

function runs(...p95s) {
  return p95s.map((p95) => ({ frames_per_s: 120, work_median_ms: 5, work_p95_ms: p95 }));
}

test('a gap inside the spread is no difference', () => {
  const result = compareRuns(runs(8, 10, 12), runs(9, 11, 13), framesVerdict);

  assert.deepEqual(result.work_p95_ms.before, { median: 10, spread: [8, 12] });
  assert.equal(result.work_p95_ms.change, 'same');
  assert.equal(result.note, undefined);
});

test('a gap wider than both spreads is slower or faster, by which way is worse', () => {
  assert.equal(compareRuns(runs(8, 9), runs(14, 15), framesVerdict).work_p95_ms.change, 'slower');
  assert.equal(compareRuns(runs(14, 15), runs(8, 9), framesVerdict).work_p95_ms.change, 'faster');
});

test('every missed run is counted, and a miss that is no slower is to check alone', () => {
  const result = compareRuns(runs(10, 18, 12), runs(11, 10, 19), framesVerdict);

  assert.deepEqual(result.limit.after, { of_medians: 'met', runs_missed: 1 });
  assert.equal(result.note, 'to check alone');
});

test('a miss that is slower than before is not excused', () => {
  const result = compareRuns(runs(10, 11), runs(20, 21), framesVerdict);

  assert.deepEqual(result.limit.after, { of_medians: 'missed', runs_missed: 2 });
  assert.equal(result.note, undefined);
});

test('comparing no runs is an error', () => {
  assert.throws(() => compareRuns([], runs(1), framesVerdict), /no runs/);
});

test('the costliest part is the one whose leaving out saves the most within its round', () => {
  const round = (all, car, hud) => ({
    nothing: { work_median_ms: all },
    car: { work_median_ms: car },
    hud: { work_median_ms: hud },
  });

  // A slow second round must not make either part look costly.
  const found = costliestPart([round(8, 7, 5), round(16, 14, 13), round(8, 7.5, 5.5)]);

  assert.equal(found.costliest, 'hud');
  assert.deepEqual(found.saved_work_ms.car, { median: 1, spread: [0.5, 2] });
  assert.deepEqual(found.saved_work_ms.hud, { median: 3, spread: [2.5, 3] });
  assert.throws(() => costliestPart([]), /no rounds/);
});

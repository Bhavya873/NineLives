// Unit tests for the all-stages training viewer's pure parts (plan: all-stages viewer): the
// panel layout, the snapshot clock, the round seeds, the camera field of view and the arena
// choice (no Gauntlet). Plain Node, no browser.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { ARENAS, arenaFromUrl, arenaName, searchWithArena } from '../src/viewer/arena-choice.ts';
import {
  CAR_RADIUS_M,
  FOV_DEG,
  VIEW_DIRECTION,
  carsBox,
  easeBox,
  fillingRowSpacing,
  fitCamera,
} from '../src/viewer/panel-camera.ts';
import { layoutPanels } from '../src/viewer/panel-layout.ts';
import { advanceClock, newSnapshotClock, onSnapshot } from '../src/viewer/snapshot-clock.ts';
import { rowSeeds } from '../src/viewer/stage-protocol.ts';

const AREA = { x: 0, y: 0, w: 1000, h: 800 };

test('every stage has a panel and the Gauntlet is gone', () => {
  assert.deepEqual(ARENAS, ['flat', 'side', 'obstacles', 'driving', 'flight']);
  assert.equal(arenaFromUrl('?arena=gauntlet'), null);
  assert.equal(arenaFromUrl('?arena=driving'), 'driving');
  assert.equal(arenaFromUrl(''), null);
  assert.ok(ARENAS.every((kind) => !/gauntlet/i.test(arenaName(kind))));
});

test('the URL keeps the focus and drops it for all stages', () => {
  assert.equal(searchWithArena('', 'flight'), '?arena=flight');
  assert.equal(searchWithArena('?arena=flight&camera=leader', null), '?camera=leader');
  assert.equal(searchWithArena('?arena=flight', null), '');
});

test('with no focus the five panels tile the area without overlapping', () => {
  const panels = layoutPanels(AREA, null);
  assert.deepEqual([...panels.keys()].sort(), [...ARENAS].sort());
  const rects = [...panels.values()];
  for (const rect of rects) {
    assert.ok(rect.x >= 0 && rect.y >= 0);
    assert.ok(rect.x + rect.w <= AREA.w + 1e-9 && rect.y + rect.h <= AREA.h + 1e-9);
    assert.ok(rect.w > 100 && rect.h > 100);
  }
  for (let a = 0; a < rects.length; a += 1) {
    for (let b = a + 1; b < rects.length; b += 1) {
      const p = rects[a];
      const q = rects[b];
      const apart =
        p.x + p.w <= q.x + 1e-9 ||
        q.x + q.w <= p.x + 1e-9 ||
        p.y + p.h <= q.y + 1e-9 ||
        q.y + q.h <= p.y + 1e-9;
      assert.ok(apart, `panels ${a} and ${b} overlap`);
    }
  }
});

test('Stage D, the long course, is twice as wide as Stage F', () => {
  const panels = layoutPanels(AREA, null);
  const driving = panels.get('driving');
  const flight = panels.get('flight');
  assert.ok(Math.abs(driving.w - 2 * flight.w) < 1e-9);
});

test('a focused stage fills the area alone', () => {
  const panels = layoutPanels(AREA, 'obstacles');
  assert.deepEqual([...panels.keys()], ['obstacles']);
  assert.deepEqual(panels.get('obstacles'), AREA);
});

test('the clock blends between the last two snapshots and waits at the latest', () => {
  const clock = newSnapshotClock();
  onSnapshot(clock, 0, true);
  onSnapshot(clock, 0.016, false);
  assert.equal(advanceClock(clock, 0), 0);
  assert.ok(Math.abs(advanceClock(clock, 0.008) - 0.5) < 1e-9);
  // Starved of snapshots, the picture holds at the latest one.
  assert.equal(advanceClock(clock, 1), 1);
  assert.equal(advanceClock(clock, 1), 1);
  // A fresh snapshot moves the span on.
  onSnapshot(clock, 0.032, false);
  assert.ok(advanceClock(clock, 0.004) < 1);
});

test('a restart (new round) shows the first snapshot as it is', () => {
  const clock = newSnapshotClock();
  onSnapshot(clock, 5, false);
  onSnapshot(clock, 5.5, false);
  advanceClock(clock, 10);
  onSnapshot(clock, 0, true);
  assert.equal(advanceClock(clock, 0.1), 1);
  assert.equal(clock.displayS, 0);
});

test('a display time that fell behind catches up to the previous snapshot', () => {
  const clock = newSnapshotClock();
  onSnapshot(clock, 0, true);
  onSnapshot(clock, 0.5, false);
  onSnapshot(clock, 1, false);
  assert.ok(clock.displayS >= clock.previousS);
});

test('rows share seeds on the drop arenas and stages, and get a block each on the obstacle arena', () => {
  assert.deepEqual(rowSeeds(40, true, 1, 3, 8), [48n, 48n, 48n]);
  assert.deepEqual(rowSeeds(0, false, 2, 3, 8), [48n, 56n, 64n]);
});

/** Where the box's corners land on screen: the largest |x| and |y| in view units (1 = edge). */
function screenReach(box, direction, aspect) {
  const { position, target } = fitCamera(box, direction, aspect);
  const sub = (a, b) => a.map((v, i) => v - b[i]);
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
  const unit = (a) => a.map((v) => v / Math.hypot(...a));
  const forward = unit(sub(target, position));
  const right = unit(cross(forward, [0, 1, 0]));
  const up = cross(right, forward);
  const slope = Math.tan((FOV_DEG * Math.PI) / 360);
  const reach = [0, 0];
  for (let n = 0; n < 8; n += 1) {
    const corner = [0, 1, 2].map((i) => (n & (1 << i) ? box.max[i] : box.min[i]));
    const from = sub(corner, position);
    const depth = dot(from, forward);
    assert.ok(depth > 0, 'the whole box is in front of the camera');
    reach[0] = Math.max(reach[0], Math.abs(dot(from, right) / depth / (slope * aspect)));
    reach[1] = Math.max(reach[1], Math.abs(dot(from, up) / depth / slope));
  }
  return reach;
}

test('a fitted camera fills the view with the cars at every panel shape', () => {
  const box = { min: [-22, 0, -22], max: [22, 4, 22] };
  for (const direction of Object.values(VIEW_DIRECTION)) {
    for (const aspect of [0.4, 0.8, 1, 1.6, 3]) {
      const [x, y] = screenReach(box, direction, aspect);
      assert.ok(x <= 0.941 && y <= 0.941, `outside the view at ${aspect}: ${x}, ${y}`);
      assert.ok(Math.max(x, y) > 0.93, `too small at ${aspect}: ${x}, ${y}`);
    }
  }
});

test('the framed box holds every car and is never tiny', () => {
  assert.equal(carsBox([], 5), null);
  const lone = carsBox([10, 1, 20], 6);
  assert.deepEqual([lone.min[0], lone.max[0], lone.min[2], lone.max[2]], [4, 16, 14, 26]);
  const spread = carsBox([0, 1, 0, 100, 8, -40], 6);
  assert.equal(spread.max[0], 100 + CAR_RADIUS_M);
  assert.equal(spread.min[2], -40 - CAR_RADIUS_M);
  assert.equal(spread.max[1], 9);
});

test('the framed box grows faster than it closes in', () => {
  const small = { min: [-5, 0, -5], max: [5, 2, 5] };
  const big = { min: [-20, 0, -20], max: [20, 2, 20] };
  const grown = easeBox(small, big, 0.1).max[0] - 5;
  const shrunk = 20 - easeBox(big, small, 0.1).max[0];
  assert.ok(grown > shrunk && shrunk > 0);
});

test('rows move apart only while that costs no size on screen', () => {
  const boxFor = (s) => ({ min: [-20, 0, -3.5 * s], max: [20, 8, 3.5 * s] });
  const spacing = (aspect) => fillingRowSpacing(boxFor, VIEW_DIRECTION.side, aspect, 5, 11);
  assert.ok(spacing(0.6) > spacing(1.2), 'a taller view spreads the rows further');
  assert.equal(spacing(3), 5, 'a wide view is already filled top to bottom');
});

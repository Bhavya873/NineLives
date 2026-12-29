// The crowd page's progress file (docs/TRAINING.md, "Progress file"): what the parser keeps,
// what it refuses, and the chart drawn from it.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { progressSvg } from '../src/viewer/progress-panel.ts';
import { parseProgress } from '../src/viewer/progress.ts';

const good = {
  format: 'ninelives-progress',
  version: 1,
  sample: false,
  iteration: 7,
  steps_per_second: 1234.5,
  scores: [
    { iteration: 0, success_rate: 0 },
    { iteration: 7, success_rate: 1 },
  ],
  best_trial: { change: 'a change', success_rate: 0.25 },
};

const parse = (fields) => parseProgress(JSON.stringify({ ...good, ...fields }));

test('a complete file is read', () => {
  assert.deepEqual(parse({}), {
    progress: {
      sample: false,
      iteration: 7,
      stepsPerSecond: 1234.5,
      scores: [
        { iteration: 0, successRate: 0 },
        { iteration: 7, successRate: 1 },
      ],
      skippedScores: 0,
      bestTrial: { change: 'a change', successRate: 0.25 },
    },
  });
});

test('the committed file is a readable sample', () => {
  const url = new URL('../public/crowd/progress.json', import.meta.url);
  const { progress } = parseProgress(readFileSync(url, 'utf8'));
  assert.equal(progress.sample, true);
  assert.equal(progress.skippedScores, 0);
  assert.ok(progress.scores.length > 1);
  assert.notEqual(progress.iteration, null);
  assert.notEqual(progress.stepsPerSecond, null);
  assert.equal(typeof progress.bestTrial, 'object');
});

test('a file that cannot be trusted is refused with a reason', () => {
  const cases = [
    ['', /not complete JSON/],
    ['{"format": "ninelives-progress",', /not complete JSON/],
    ['[]', /not a "ninelives-progress" file/],
    ['null', /not a "ninelives-progress" file/],
    [JSON.stringify({ ...good, format: 'other' }), /not a "ninelives-progress" file/],
    [JSON.stringify({ ...good, version: 2 }), /version/],
    [JSON.stringify({ ...good, sample: undefined }), /sample data/],
    [JSON.stringify({ ...good, sample: 'false' }), /sample data/],
  ];
  for (const [text, reason] of cases) {
    assert.match(parseProgress(text).problem ?? '', reason, text);
  }
});

test('each missing or invalid field is left out on its own', () => {
  const cases = [
    ['iteration', 'iteration', [undefined, -1, 1.5, '7', null]],
    ['steps_per_second', 'stepsPerSecond', [undefined, 0, -5, '10', null]],
    ['scores', 'scores', [undefined, null, {}, 'none']],
    ['best_trial', 'bestTrial', [undefined, 'x', [], {}]],
    [
      'best_trial',
      'bestTrial',
      [
        { change: ' ', success_rate: 0.5 },
        { change: 'a', success_rate: 1.1 },
        { change: 'a', success_rate: -0.1 },
        { success_rate: 0.5 },
      ],
    ],
  ];
  const whole = parse({}).progress;
  for (const [field, key, values] of cases) {
    for (const value of values) {
      const { progress } = parse({ [field]: value });
      assert.deepEqual(progress, { ...whole, [key]: null }, `${field}: ${JSON.stringify(value)}`);
    }
  }
});

test('a number too large for JSON is not a speed', () => {
  const text = JSON.stringify(good).replace('1234.5', '1e999');
  assert.equal(parseProgress(text).progress.stepsPerSecond, null);
});

test('no kept trial is not the same as a missing one', () => {
  assert.equal(parse({ best_trial: null }).progress.bestTrial, 'none');
});

test('bad and out-of-order score points are dropped and counted', () => {
  const { progress } = parse({
    scores: [
      { iteration: 1, success_rate: 0.1 },
      { iteration: 1, success_rate: 0.2 },
      { iteration: 0, success_rate: 0.2 },
      { iteration: 2, success_rate: 1.5 },
      { iteration: 3, success_rate: -1 },
      { iteration: -4, success_rate: 0.5 },
      { iteration: 5 },
      null,
      [6, 0.5],
      { iteration: 8, success_rate: 0.9 },
    ],
  });
  assert.deepEqual(progress.scores, [
    { iteration: 1, successRate: 0.1 },
    { iteration: 8, successRate: 0.9 },
  ]);
  assert.equal(progress.skippedScores, 8);
  assert.deepEqual(parse({ scores: [] }).progress.scores, []);
});

const points = (count, step = 1) =>
  Array.from({ length: count }, (_, index) => ({ iteration: index * step, successRate: 0.5 }));

const tickLabels = (svg) =>
  [...svg.matchAll(/y="105"[^>]*class="chart-text">([^<]*)</g)].map((match) => match[1]);

test('the chart draws a single point, at iteration 0 too', () => {
  const atZero = progressSvg(points(1), 300);
  assert.equal(atZero.match(/<circle/g)?.length, 1);
  assert.deepEqual(tickLabels(atZero), ['0 iterations']);
  assert.doesNotMatch(atZero, /NaN|Infinity|undefined/);
  const later = progressSvg([{ iteration: 40, successRate: 1 }], 300);
  assert.match(later, /cx="292\.0" cy="10\.0"/);
  assert.match(later, /aria-label="100% at iteration 40"/);
});

test('the chart labels iterations at the start, middle and end', () => {
  assert.deepEqual(tickLabels(progressSvg(points(3, 2000), 300)), [
    '0',
    '2,000',
    '4,000 iterations',
  ]);
  assert.deepEqual(tickLabels(progressSvg(points(2), 300)), ['0', '1 iteration']);
});

test('a long curve keeps only the latest dot', () => {
  assert.equal(progressSvg(points(40), 300).match(/<circle/g)?.length, 40);
  assert.equal(progressSvg(points(41), 300).match(/<circle/g)?.length, 1);
});

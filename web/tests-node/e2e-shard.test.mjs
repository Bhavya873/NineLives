// The browser tests' shards: together they hold every test once.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { listTests, parseShard, pickShard } from '../scripts/e2e-shard.mjs';

const spec = (id, title) => ({ id, title });
const report = {
  suites: [
    {
      title: 'a.spec.ts',
      file: 'a.spec.ts',
      specs: [spec('1', 'boots'), spec('2', 'drives')],
      suites: [
        {
          title: 'phone',
          specs: [spec('3', 'fits')],
          suites: [{ title: 'sideways', specs: [spec('4', 'turns')] }],
        },
        { title: '', specs: [spec('6', 'stops')] },
      ],
    },
    { title: 'b.spec.ts', file: 'b.spec.ts', specs: [spec('5', 'boots')] },
  ],
};

test('a test is listed with its file and the groups it is in', () => {
  assert.deepEqual(
    listTests(report).map(({ line }) => line),
    [
      'a.spec.ts › boots',
      'a.spec.ts › drives',
      'a.spec.ts › phone › fits',
      'a.spec.ts › phone › sideways › turns',
      'a.spec.ts › stops',
      'b.spec.ts › boots',
    ],
  );
});

test('a test keeps the file it is in, which helps to say how long it takes', () => {
  const files = new Set(listTests(report).map(({ file }) => file));

  assert.deepEqual([...files], ['a.spec.ts', 'b.spec.ts']);
});

test('every test is in exactly one shard, and neighbours are in different ones', () => {
  const tests = Array.from({ length: 105 }, (_, index) => ({
    id: `${index}`,
    line: `a.spec.ts › test ${index}`,
  }));
  for (let count = 1; count <= 12; count += 1) {
    const shards = Array.from({ length: count }, (_, index) =>
      pickShard(tests, { number: index + 1, count }),
    );
    const ids = shards.flat().map(({ id }) => id);

    assert.equal(ids.length, tests.length);
    assert.equal(new Set(ids).size, tests.length);
    const sizes = shards.map((shard) => shard.length);
    assert.ok(Math.max(...sizes) - Math.min(...sizes) <= 1);
  }
});

test('the slow tests are spread, so that every shard takes about the same time', () => {
  const slow = {
    file: 'viewer-layout.spec.ts',
    line: 'viewer-layout.spec.ts › all stages at 1280x800 say what is not shown',
    time: 45,
  };
  const other = { file: 'new.spec.ts', line: 'new.spec.ts › boots', time: 5 };
  const tests = [...Array(90).fill(other), ...Array(15).fill(slow)];
  const times = Array.from({ length: 8 }, (_, index) =>
    pickShard(tests, { number: index + 1, count: 8 }).reduce((sum, { time }) => sum + time, 0),
  );

  assert.ok(Math.max(...times) - Math.min(...times) <= 5, `${times}`);
});

test('a shard that does not exist is refused', () => {
  assert.deepEqual(parseShard('2/8'), { number: 2, count: 8 });
  for (const wrong of ['0/8', '9/8', '2', '2/', 'a/b', '1/0', undefined]) {
    assert.throws(() => parseShard(wrong), /written like 2\/8/);
  }
});

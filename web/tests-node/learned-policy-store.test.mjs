// The player's own policy (src/learning/learned-policy-store.ts) on a fake IndexedDB.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createDatabase } from '../src/learning/indexed-db.ts';
import { createLearnedPolicyStore } from '../src/learning/learned-policy-store.ts';
import { fakeIndexedDB } from './fake-indexeddb.mjs';

function newStore() {
  const factory = fakeIndexedDB();
  return { factory, store: createLearnedPolicyStore(createDatabase(factory, 20)) };
}

test('the saved policy comes back for the same shipped policy', async () => {
  const { store } = newStore();

  assert.equal(await store.save('shipped-1', 'mine'), true);

  assert.equal(await store.load('shipped-1'), 'mine');
});

test('a new shipped policy drops the saved one for good', async () => {
  const { store } = newStore();
  await store.save('shipped-1', 'mine');

  assert.equal(await store.load('shipped-2'), null);

  assert.equal(await store.load('shipped-1'), null);
});

test('reset deletes the saved policy', async () => {
  const { store } = newStore();
  await store.save('shipped-1', 'mine');

  assert.equal(await store.reset(), true);

  assert.equal(await store.load('shipped-1'), null);
});

test('a damaged row loads as nothing', async () => {
  const { factory, store } = newStore();
  await store.save('shipped-1', 'mine');
  factory.rows('policy').set('player', { key: 'player', shippedHash: 'shipped-1' });

  assert.equal(await store.load('shipped-1'), null);
});

test('blocked and full storage are reported, never thrown', async () => {
  const { factory, store } = newStore();
  factory.failure = 'blocked';
  assert.equal(await store.load('shipped-1'), null);
  assert.equal(await store.save('shipped-1', 'mine'), false);
  assert.equal(await store.reset(), false);

  factory.failure = 'full';
  assert.equal(await store.save('shipped-1', 'mine'), false);
});

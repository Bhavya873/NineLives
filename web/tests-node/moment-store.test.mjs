// Saved crash moments (src/learning/moment-store.ts) on a fake IndexedDB. Plain Node.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createDatabase } from '../src/learning/indexed-db.ts';
import { createMomentStore, MAX_SAVED_MOMENTS } from '../src/learning/moment-store.ts';
import { fakeIndexedDB } from './fake-indexeddb.mjs';

const moment = (id) => ({ id, json: `{"n":"${id}"}` });

function newStore() {
  const factory = fakeIndexedDB();
  const database = createDatabase(factory, 20);
  return { factory, store: createMomentStore(database) };
}

test('moments are listed oldest first, and the same id is saved once', async () => {
  const { store } = newStore();

  assert.equal(await store.add(moment('b')), 'added');
  assert.equal(await store.add(moment('a')), 'added');
  assert.equal(await store.add(moment('b')), 'known');

  assert.deepEqual(await store.list(), [moment('b'), moment('a')]);
});

test(`at most ${MAX_SAVED_MOMENTS} are kept, the oldest out first`, async () => {
  const { store } = newStore();

  for (let n = 0; n < MAX_SAVED_MOMENTS + 3; n += 1) {
    await store.add(moment(`m${n}`));
  }

  const ids = (await store.list()).map((saved) => saved.id);
  assert.equal(ids.length, MAX_SAVED_MOMENTS);
  assert.equal(ids[0], 'm3');
  assert.equal(ids.at(-1), `m${MAX_SAVED_MOMENTS + 2}`);
});

test('two crashes added at once are both kept', async () => {
  const { store } = newStore();

  await Promise.all([store.add(moment('a')), store.add(moment('b'))]);

  assert.equal((await store.list()).length, 2);
});

test('clear deletes everything', async () => {
  const { store } = newStore();
  await store.add(moment('a'));

  assert.equal(await store.clear(), true);

  assert.deepEqual(await store.list(), []);
});

test('damaged rows are ignored', async () => {
  const { factory, store } = newStore();
  await store.add(moment('a'));
  factory.rows('moments').set('bad', { id: 'bad', json: 7, order: 'x' });

  assert.equal(await store.add(moment('b')), 'added');

  assert.deepEqual(await store.list(), [moment('a'), moment('b')]);
});

for (const failure of ['blocked', 'error', 'hang', 'throw']) {
  test(`storage that fails to open (${failure}) is reported, never thrown`, async () => {
    const { factory, store } = newStore();
    factory.failure = failure;

    assert.equal(await store.add(moment('a')), 'unsaved');
    assert.equal(await store.list(), null);
    assert.equal(await store.clear(), false);
  });
}

test('full storage keeps what was there', async () => {
  const { factory, store } = newStore();
  await store.add(moment('a'));
  factory.failure = 'full';

  assert.equal(await store.add(moment('b')), 'unsaved');

  assert.deepEqual(await store.list(), [moment('a')]);
});

test('a browser with no IndexedDB is reported, never thrown', async () => {
  const store = createMomentStore(createDatabase(undefined));

  assert.equal(await store.add(moment('a')), 'unsaved');
  assert.equal(await store.list(), null);
});

test('storage works again once it is no longer blocked', async () => {
  const { factory, store } = newStore();
  factory.failure = 'blocked';
  await store.add(moment('a'));

  factory.failure = null;

  assert.equal(await store.add(moment('a')), 'added');
});

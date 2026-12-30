// The wiring behind the pause menu (src/learning/learning.ts): real stores on a fake
// IndexedDB, with a recording server choice and panel. Also the panel's words.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createDatabase } from '../src/learning/indexed-db.ts';
import { createLearnedPolicyStore } from '../src/learning/learned-policy-store.ts';
import { createLearning } from '../src/learning/learning.ts';
import { createMomentStore } from '../src/learning/moment-store.ts';
import { crashCountText, practiceText, verdictText } from '../src/learning/panel-text.ts';
import { fakeIndexedDB } from './fake-indexeddb.mjs';

function setup({ server = true } = {}) {
  const factory = fakeIndexedDB();
  const database = createDatabase(factory, 20);
  const log = [];
  let on = false;
  let actions;
  let shown;
  const learning = createLearning({
    moments: createMomentStore(database),
    policies: createLearnedPolicyStore(database),
    sharing: {
      checkServer: async () => server,
      isOn: () => on,
      setOn: (next) => (on = next),
      share: (json) => log.push(`share ${json}`),
      dropQueued: () => log.push('drop queued'),
    },
    createPanel: (given) => {
      actions = given;
      return {
        render: (state) => (shown = { ...state }),
        cancelConfirm: () => false,
        clear() {},
      };
    },
  });
  learning.connectLearner({
    reset: () => log.push('reset learner'),
    forgetCrashes: () => log.push('forget crashes'),
  });
  return { factory, learning, log, actions: () => actions, shown: () => shown };
}

test('a new crash is counted and offered for sharing once', async () => {
  const { learning, log, shown } = setup();

  await learning.addCrash({ id: 'a', json: 'A' });
  await learning.addCrash({ id: 'a', json: 'A' });

  assert.equal(shown().savedCrashes, 1);
  assert.deepEqual(log, ['share A']);
});

test('the sharing switch shows only when there is a server', async () => {
  for (const [server, expected] of [
    [true, 'off'],
    [false, 'hidden'],
  ]) {
    const { learning, shown } = setup({ server });
    assert.equal(shown().sharing, 'hidden');

    await learning.menuOpened();

    assert.equal(shown().sharing, expected);
  }
});

test('deleting crashes empties the store, the send queue and the learner', async () => {
  const { learning, log, actions, shown } = setup();
  await learning.addCrash({ id: 'a', json: 'A' });

  assert.equal(await actions().delete(), true);

  assert.equal(shown().savedCrashes, 0);
  assert.deepEqual(log.slice(1), ['drop queued', 'forget crashes']);
});

test('reset tells the learner and deletes the saved policy', async () => {
  const { learning, log, actions } = setup();
  await learning.policies.save('shipped', 'mine');

  assert.equal(await actions().reset(), true);

  assert.deepEqual(log, ['reset learner']);
  assert.equal(await learning.policies.load('shipped'), null);
});

test('blocked storage shows as unavailable and failed actions say so', async () => {
  const { factory, learning, actions, shown } = setup();
  factory.failure = 'blocked';

  await learning.menuOpened();

  assert.equal(shown().savedCrashes, 'unavailable');
  assert.equal(await actions().delete(), false);
  assert.equal(await actions().reset(), false);
});

test('the words say plainly when practice has not helped', () => {
  assert.equal(verdictText({ cases: 8, savesBefore: 3, savesAfter: 3 }), 'No improvement yet');
  assert.equal(verdictText({ cases: 8, savesBefore: 3, savesAfter: 2 }), 'No improvement yet');
  assert.equal(verdictText({ cases: 8, savesBefore: 3, savesAfter: 5 }), '2 more than before');
  assert.equal(crashCountText(1), '1 crash saved');
  assert.equal(
    practiceText({ kind: 'on', running: false, practised: 0, policyChanged: false, test: null }),
    'No practice yet',
  );
});

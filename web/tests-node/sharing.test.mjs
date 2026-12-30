// Sharing moments (src/sharing/sharing.ts) with a fake server, fake time and fake storage.
/* global Response, setImmediate */
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { REQUEST_TIMEOUT_MS } from '../src/sharing/moments-server.ts';
import { BACKOFF_MS, createSharing, SHARE_KEY } from '../src/sharing/sharing.ts';

/** Lets every pending promise run. */
const settle = () => new Promise((resolve) => setImmediate(resolve));

function fakeTime() {
  const timers = new Map();
  let nowMs = 0;
  let nextId = 0;
  return {
    setTimeout(run, ms) {
      nextId += 1;
      timers.set(nextId, { run, atMs: nowMs + ms });
      return nextId;
    },
    clearTimeout: (id) => timers.delete(id),
    waiting: () => timers.size,
    async advance(ms) {
      await settle();
      nowMs += ms;
      for (const [id, timer] of [...timers]) {
        if (timer.atMs <= nowMs) {
          timers.delete(id);
          timer.run();
        }
      }
      await settle();
    },
  };
}

function fakeStorage(initial) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
  };
}

/**
 * A server whose POSTs answer with `answers` in turn (then 201). An answer is a status,
 * 'offline' or 'hang' (no answer until the request is aborted).
 */
function newSharing({
  answers = [],
  health = 'ok\n',
  stored = { [SHARE_KEY]: 'on' },
  storage = fakeStorage(stored),
} = {}) {
  const posts = [];
  const healthChecks = [];
  const time = fakeTime();
  const fetch = async (url, init) => {
    if (url === '/api/health') {
      healthChecks.push(url);
      if (health === 'offline') {
        throw new TypeError('offline');
      }
      return new Response(health);
    }
    posts.push({ url, init });
    const answer = answers.shift() ?? 201;
    if (answer === 'offline') {
      throw new TypeError('offline');
    }
    if (answer === 'hang') {
      return new Promise((_, reject) => {
        init.signal.addEventListener('abort', () => reject(new Error('aborted')));
      });
    }
    return new Response(null, { status: answer });
  };
  const sharing = createSharing({ fetch, storage, ...time });
  const sent = () => posts.map((post) => post.init.body);
  return { sharing, posts, sent, healthChecks, time, storage };
}

test('it is off until turned on, and the choice is remembered', async () => {
  const { sharing, posts, storage } = newSharing({ stored: {} });
  assert.equal(sharing.isOn(), false);
  sharing.share('a');
  await settle();
  assert.equal(posts.length, 0);

  sharing.setOn(true);

  assert.equal(storage.getItem(SHARE_KEY), 'on');
});

test('moments are posted one at a time, in order, as JSON', async () => {
  const { sharing, posts, sent, time } = newSharing({ answers: ['hang'] });
  sharing.share('a');
  sharing.share('b');
  await settle();
  assert.deepEqual(sent(), ['a']);

  await time.advance(REQUEST_TIMEOUT_MS);
  await time.advance(BACKOFF_MS[0]);

  assert.deepEqual(sent(), ['a', 'a', 'b']);
  assert.equal(posts[0].url, '/api/moments');
  assert.equal(posts[0].init.method, 'POST');
  assert.equal(posts[0].init.headers['Content-Type'], 'application/json');
  assert.equal(posts[0].init.credentials, 'omit');
});

for (const status of [200, 201, 413, 422]) {
  test(`after ${status} the next moment is sent at once`, async () => {
    const { sharing, sent } = newSharing({ answers: [status] });

    sharing.share('a');
    sharing.share('b');
    await settle();

    assert.deepEqual(sent(), ['a', 'b']);
  });
}

for (const answer of [429, 500, 'offline']) {
  test(`after ${answer} the same moment is retried later`, async () => {
    const { sharing, sent, time } = newSharing({ answers: [answer] });
    sharing.share('a');
    await time.advance(BACKOFF_MS[0] - 1);
    assert.deepEqual(sent(), ['a']);

    await time.advance(1);

    assert.deepEqual(sent(), ['a', 'a']);
  });
}

test('the pauses grow, then it gives up for the visit', async () => {
  const { sharing, sent, time } = newSharing({ answers: Array(20).fill(500) });
  sharing.share('a');
  for (const pauseMs of BACKOFF_MS) {
    await time.advance(pauseMs);
  }
  sharing.share('b');
  await time.advance(10 * BACKOFF_MS.at(-1));

  assert.equal(sent().length, BACKOFF_MS.length + 1);
  assert.equal(time.waiting(), 0);
});

test('507 means full: nothing more is sent', async () => {
  const { sharing, sent } = newSharing({ answers: [507] });
  sharing.share('a');
  sharing.share('b');
  await settle();
  sharing.share('c');
  await settle();

  assert.deepEqual(sent(), ['a']);
});

test('turning it off stops the request in flight and everything queued', async () => {
  const { sharing, posts, sent, time, storage } = newSharing({ answers: ['hang'] });
  sharing.share('a');
  sharing.share('b');
  await settle();

  sharing.setOn(false);
  await time.advance(10 * BACKOFF_MS.at(-1));

  assert.equal(posts[0].init.signal.aborted, true);
  assert.deepEqual(sent(), ['a']);
  assert.equal(storage.getItem(SHARE_KEY), null);
});

test('turning it off during a pause cancels the retry', async () => {
  const { sharing, sent, time } = newSharing({ answers: [429] });
  sharing.share('a');
  await settle();

  sharing.setOn(false);
  await time.advance(BACKOFF_MS[0]);

  assert.deepEqual(sent(), ['a']);
  assert.equal(time.waiting(), 0);
});

test('turning it on again sends only new moments', async () => {
  const { sharing, sent } = newSharing({ answers: ['hang'] });
  sharing.share('a');
  await settle();
  sharing.setOn(false);

  sharing.setOn(true);
  sharing.share('b');
  await settle();

  assert.deepEqual(sent(), ['a', 'b']);
});

test('the server is asked once', async () => {
  const { sharing, healthChecks } = newSharing();

  assert.equal(await sharing.checkServer(), true);
  sharing.share('a');
  await settle();
  await sharing.checkServer();

  assert.equal(healthChecks.length, 1);
});

for (const health of ['offline', '<!doctype html><title>Nine Lives</title>']) {
  test(`with no server (${health.slice(0, 9)}) nothing is posted`, async () => {
    const { sharing, posts } = newSharing({ health });

    sharing.share('a');
    await settle();

    assert.equal(await sharing.checkServer(), false);
    assert.equal(posts.length, 0);
  });
}

test('turning it off holds when storage is full', () => {
  const storage = fakeStorage({ [SHARE_KEY]: 'on' });
  storage.setItem = () => {
    throw new Error('QuotaExceededError');
  };
  const { sharing } = newSharing({ storage });

  sharing.setOn(false);

  assert.equal(newSharing({ storage }).sharing.isOn(), false);
});

test('turning it off in one tab stops the other: its queue and its request', async () => {
  const storage = fakeStorage({ [SHARE_KEY]: 'on' });
  const here = newSharing({ storage });
  const there = newSharing({ storage, answers: ['hang'] });
  there.sharing.share('a');
  there.sharing.share('b');
  await settle();

  here.sharing.setOn(false);
  there.sharing.storageChanged(SHARE_KEY);
  there.sharing.share('c');
  await there.time.advance(10 * BACKOFF_MS.at(-1));

  assert.equal(there.sharing.isOn(), false);
  assert.equal(there.posts[0].init.signal.aborted, true);
  assert.deepEqual(there.sent(), ['a']);
});

test('other storage keys change nothing, and clearing all storage turns it off', () => {
  const storage = fakeStorage({ [SHARE_KEY]: 'on' });
  const { sharing } = newSharing({ storage });
  storage.removeItem(SHARE_KEY);
  sharing.storageChanged('someone.else');
  assert.equal(sharing.isOn(), true);

  sharing.storageChanged(null);

  assert.equal(sharing.isOn(), false);
});

test('blocked storage leaves it off, and the choice still works', () => {
  const blocked = {
    getItem() {
      throw new Error('blocked');
    },
    setItem() {
      throw new Error('blocked');
    },
    removeItem() {
      throw new Error('blocked');
    },
  };
  const sharing = createSharing({
    fetch: async () => new Response('ok'),
    storage: blocked,
    ...fakeTime(),
  });
  assert.equal(sharing.isOn(), false);

  sharing.setOn(true);

  assert.equal(sharing.isOn(), true);
});

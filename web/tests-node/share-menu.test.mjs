// The switch and the crash hand-over (src/sharing/share-menu.ts), with fake sharing, panel and
// storage events. Also the consent sentence against a real moment from the wasm build.
/* global Response, Event, EventTarget, setImmediate */
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createShareMenu } from '../src/sharing/share-menu.ts';
import { SHARING_SENTENCE } from '../src/sharing/share-text.ts';
import { createSharing, SHARE_KEY } from '../src/sharing/sharing.ts';
import { crashFromADrop, newGame } from './load-wasm.mjs';

const settle = () => new Promise((resolve) => setImmediate(resolve));

/** Tabs on one storage: a write in one raises a storage event in the others. `health` holds
 * the next health answers, then `server` decides. */
function browser({ server = true, health = [] } = {}) {
  const values = new Map();
  const tabs = [];
  const requests = [];
  const open = () => {
    const tab = { view: undefined, page: new EventTarget() };
    tabs.push(tab);
    const changed = (key) =>
      tabs
        .filter((other) => other !== tab)
        .forEach((other) => other.page.dispatchEvent(Object.assign(new Event('storage'), { key })));
    const sharing = createSharing({
      fetch: async (url) => {
        requests.push(url);
        const there = url === '/api/health' ? (health.shift() ?? server) : true;
        return new Response(there ? 'ok' : 'not found');
      },
      storage: {
        getItem: (key) => values.get(key) ?? null,
        setItem(key, value) {
          values.set(key, value);
          changed(key);
        },
        removeItem(key) {
          values.delete(key);
          changed(key);
        },
      },
      setTimeout: () => 0,
      clearTimeout: () => {},
    });
    tab.menu = createShareMenu({
      sharing,
      createPanel: (setOn) => {
        tab.click = setOn;
        return (view) => (tab.view = view);
      },
      page: tab.page,
    });
    tab.sharing = sharing;
    return tab;
  };
  return { open, values, requests };
}

test('the section shows with a server, and is hidden without one while off', async () => {
  for (const [server, view] of [
    [true, 'off'],
    [false, 'hidden'],
  ]) {
    const tab = browser({ server }).open();
    assert.equal(tab.view, 'hidden');

    await tab.menu.menuOpened();

    assert.equal(tab.view, view);
  }
});

test('with sharing on and no server the switch stays, until it is turned off', async () => {
  const { open, values } = browser({ server: false });
  values.set(SHARE_KEY, 'on');
  const tab = open();

  await tab.menu.menuOpened();
  assert.equal(tab.view, 'on');

  tab.click(false);
  assert.equal(tab.view, 'hidden');
});

test('turning it off in one tab redraws the others', async () => {
  const { open } = browser();
  const [first, second] = [open(), open()];
  await first.menu.menuOpened();
  await second.menu.menuOpened();
  first.click(true);
  assert.equal(second.view, 'on');

  second.click(false);

  assert.equal(first.view, 'off');
});

test('a failed health check is asked again, and the next crash is posted', async () => {
  const { open, values, requests } = browser({ health: [false] });
  values.set(SHARE_KEY, 'on');
  const tab = open();

  tab.menu.crashed(() => 'first');
  await settle();
  tab.menu.crashed(() => 'second');
  await settle();
  tab.click(false);

  assert.deepEqual(requests, ['/api/health', '/api/health', '/api/moments']);
  // The crash's check found the server, so the switch stays on offer.
  assert.equal(tab.view, 'off');
});

test('two callers at once make one health request, and a success is kept', async () => {
  const { open, requests } = browser();
  const tab = open();

  await Promise.all([tab.sharing.checkServer(), tab.menu.menuOpened()]);
  await tab.menu.menuOpened();

  assert.deepEqual(requests, ['/api/health']);
});

test('a page back from the cache reads the choice again', async () => {
  const { open, values } = browser();
  values.set(SHARE_KEY, 'on');
  const tab = open();
  await tab.menu.menuOpened();
  const show = (persisted) =>
    tab.page.dispatchEvent(Object.assign(new Event('pageshow'), { persisted }));
  values.delete(SHARE_KEY); // turned off elsewhere, with no storage event here

  show(false);
  assert.equal(tab.view, 'on');
  show(true);

  assert.equal(tab.view, 'off');
  tab.menu.crashed(() => assert.fail('a moment was taken with sharing off'));
});

test('the moment is taken only with sharing on, and errors stay inside', async () => {
  const tab = browser().open();
  let taken = 0;
  tab.menu.crashed(() => String((taken += 1)));
  assert.equal(taken, 0);

  await tab.menu.menuOpened();
  tab.click(true);
  const { warn } = console;
  const warnings = [];
  console.warn = (...said) => warnings.push(said);
  tab.menu.crashed(() => {
    throw new Error('wasm');
  });
  console.warn = warn;

  assert.equal(warnings.length, 1);
});

test('the consent sentence names every field of a real moment', () => {
  /** The words of the sentence that cover each field. A new field has none, and fails. */
  const words = {
    v: 'game version',
    physics_hash: 'game version',
    course: 'course',
    mode: 'air mode',
    'wind.level': 'wind',
    'wind.yaw_rad': 'wind',
    position_m: 'car position',
    rotation_xyzw: 'tilt',
    velocity_m_s: 'speed',
    spin_rad_s: 'spin',
    air_kg: 'air',
  };
  const fields = Object.entries(JSON.parse(crashFromADrop(newGame()))).flatMap(([name, value]) =>
    name === 'wind' ? Object.keys(value).map((part) => `wind.${part}`) : [name],
  );
  const named = SHARING_SENTENCE.replace(/^.*: |\.$/g, '').split(/, | and /);

  assert.deepEqual(fields.sort(), Object.keys(words).sort());
  assert.deepEqual([...named].sort(), [...new Set(Object.values(words))].sort());
});

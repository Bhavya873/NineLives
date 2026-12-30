// The switch and the crash hand-over (src/sharing/share-menu.ts), with fake sharing, panel and
// storage events. Also the consent sentence against a real moment from the wasm build.
/* global Response */
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createShareMenu } from '../src/sharing/share-menu.ts';
import { SHARING_SENTENCE } from '../src/sharing/share-text.ts';
import { createSharing, SHARE_KEY } from '../src/sharing/sharing.ts';
import { crashFromADrop, newGame } from './load-wasm.mjs';

/** Tabs on one storage: a write in one raises a storage event in the others. */
function browser({ server = true } = {}) {
  const values = new Map();
  const tabs = [];
  const open = () => {
    const tab = { view: undefined, onStorage: () => {} };
    tabs.push(tab);
    const changed = (key) => tabs.forEach((other) => other !== tab && other.onStorage(key));
    const sharing = createSharing({
      fetch: async () => new Response(server ? 'ok' : 'not found'),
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
      onStorage: (listener) => (tab.onStorage = listener),
    });
    return tab;
  };
  return { open, values };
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

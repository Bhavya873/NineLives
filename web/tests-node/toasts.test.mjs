// Unit tests for the centre toasts (SPEC §11.5): which events get a toast and what it
// says. Plain Node, no browser.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  createToasts,
  showNoAirIfNew,
  showToast,
  toastForEvents,
  updateToasts,
} from '../src/ui/toasts.ts';
import { CrashCode, EventKind } from './load-wasm.mjs';

test('a save toast says Saved, with no numbers', () => {
  const events = new Float32Array([EventKind.Save, 1.2, 14.25, 2.0, 3.5]);

  assert.deepEqual(toastForEvents(events), { text: 'Saved', tone: 'success' });
});

test('a flip save reads the same: the stunt toast names the flip', () => {
  const events = new Float32Array([EventKind.Save, 1.8, 9.0, 3.0, 3.5]);

  assert.deepEqual(toastForEvents(events), { text: 'Saved', tone: 'success' });
});

test('a crash after a save in the same frame wins, with its cause', () => {
  const events = new Float32Array([
    EventKind.Save,
    1.2,
    14.25,
    2.0,
    3.5,
    EventKind.Crash,
    CrashCode.UpsideDown,
    0,
    0,
    0,
  ]);

  assert.equal(toastForEvents(events)?.text, 'Crashed: landed on the roof');
});

test('each crash cause has its short words', () => {
  const say = (code) => toastForEvents(new Float32Array([EventKind.Crash, code, 0, 0, 0]))?.text;

  assert.equal(say(CrashCode.HardImpact), 'Crashed: hit too hard');
  assert.equal(say(CrashCode.Stuck), 'Crashed: stuck on its side');
  assert.equal(say(CrashCode.OutOfBounds), 'Back in bounds');
});

test('airborne and respawn events get no toast', () => {
  const events = new Float32Array([
    EventKind.AirborneStart,
    0,
    0,
    0,
    0,
    EventKind.Respawn,
    0,
    0,
    0,
    0,
  ]);

  assert.equal(toastForEvents(events), null);
});

/** A stand-in for the toast's page element: only the fields the module uses. */
function fakeElement() {
  return { hidden: true, textContent: '', dataset: {}, offsetWidth: 0 };
}

const SAVED = { text: 'Saved', tone: 'success' };

test('no air shows once, and again only after the tank was full', () => {
  const toasts = createToasts(fakeElement());

  showNoAirIfNew(toasts, true, 0.01, 0);
  assert.equal(toasts.element.textContent, 'Out of air');
  toasts.element.hidden = true;
  showNoAirIfNew(toasts, false, 0.3, 100);
  showNoAirIfNew(toasts, true, 0.01, 200);
  assert.equal(toasts.element.hidden, true, 'not re-armed before the tank was full');
  showNoAirIfNew(toasts, false, 1, 300);
  showNoAirIfNew(toasts, true, 0.01, 400);

  assert.equal(toasts.element.hidden, false);
});

test('no air never covers a toast that is already showing', () => {
  const toasts = createToasts(fakeElement());
  showToast(toasts, SAVED, 0);

  showNoAirIfNew(toasts, true, 0.01, 10);

  assert.equal(toasts.element.textContent, 'Saved');
});

test('a toast fades near the end and is gone after 1.4 s', () => {
  const toasts = createToasts(fakeElement());
  showToast(toasts, SAVED, 0);
  updateToasts(toasts, 1000);
  assert.equal(toasts.element.dataset.leaving, undefined);
  updateToasts(toasts, 1250);
  assert.equal(toasts.element.dataset.leaving, 'true');
  assert.equal(toasts.element.hidden, false);
  updateToasts(toasts, 1450);
  assert.equal(toasts.element.hidden, true);
});

test('a danger toast stays up 2 s', () => {
  const toasts = createToasts(fakeElement());
  showToast(toasts, { text: 'Crashed', tone: 'danger' }, 0);
  updateToasts(toasts, 1900);
  assert.equal(toasts.element.hidden, false);
  updateToasts(toasts, 2100);
  assert.equal(toasts.element.hidden, true);
});

test('a crash toast carries the danger tone and a save toast the success tone', () => {
  const crash = toastForEvents(new Float32Array([EventKind.Crash, CrashCode.HardImpact, 0, 0, 0]));
  const save = toastForEvents(new Float32Array([EventKind.Save, 1.2, 14, 2, 3.5]));
  const bounds = toastForEvents(
    new Float32Array([EventKind.Crash, CrashCode.OutOfBounds, 0, 0, 0]),
  );

  assert.equal(crash?.tone, 'danger');
  assert.equal(save?.tone, 'success');
  assert.equal(bounds?.tone, 'neutral', 'back in bounds is a free respawn, not a crash');
});

test('running out of air shows as a danger toast', () => {
  const toasts = createToasts(fakeElement());
  showNoAirIfNew(toasts, true, 0.01, 0);
  assert.equal(toasts.element.dataset.tone, 'danger');
});

test('a toast replaced mid-fade is visible again and no longer leaving', () => {
  const toasts = createToasts(fakeElement());
  showToast(toasts, SAVED, 0);
  updateToasts(toasts, 1250);
  assert.equal(toasts.element.dataset.leaving, 'true');

  showToast(toasts, { text: 'Crashed', tone: 'danger' }, 1260);

  assert.equal(toasts.element.dataset.leaving, undefined);
  assert.equal(toasts.element.hidden, false);
  assert.equal(toasts.element.dataset.tone, 'danger');
});

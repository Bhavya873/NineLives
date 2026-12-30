// Text audit: lists every visible string of the game page, the viewer page and the UI modules,
// and fails when a sentence is over six words, a toast has "!" or a g number, or a toast is long.
// Plain Node. Strings built from live numbers (speeds, counts) are checked with a sample number.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import {
  STUNT_NAME,
  stuntToastForEvents,
  StuntEvent,
  RefusedReason,
} from '../src/game/stunt-requests.ts';
import {
  ARENAS,
  PANEL_FAILED_TEXT,
  PANEL_STARTING_TEXT,
  arenaName,
  panelCountsText,
} from '../src/viewer/arena-choice.ts';
import {
  CONFIRMATIONS,
  crashCountText,
  NOTICES,
  practiceText,
  SHARING_SENTENCE,
  verdictText,
} from '../src/learning/panel-text.ts';
import { approachHintText, tooSlowWarning } from '../src/ui/approach-hud.ts';
import { MOTION_HINT_TEXT, SWIPE_HINT_TEXT } from '../src/ui/air-hint.ts';
import { HOP_BLOCKED_TEXT, MODE_TEXT, nozzleWhoText } from '../src/ui/hud.ts';
import { savesText } from '../src/ui/lives.ts';
import { BACK_IN_BOUNDS_TEXT, NO_AIR_TEXT, toastForEvents } from '../src/ui/toasts.ts';
import { changeText } from '../src/viewer/results.ts';
import { ControllerCode, CrashCode, EventKind } from './load-wasm.mjs';

const MAX_WORDS = 6;

/** Consent text names every field that is sent, so it may run longer than six words. It is
 * set from the module, not written in index.html, and kept out of the list below. */
const DISCLOSURE = SHARING_SENTENCE;

/** Every wording of the pause menu's learning section but the disclosure. */
function learningStrings() {
  const practice = (running, practised) =>
    practiceText({ kind: 'on', running, practised, policyChanged: false, test: null });
  return [
    ...['loading', 'unavailable', 0, 1, 12].map(crashCountText),
    practice(true, 3),
    practice(false, 0),
    practice(false, 12),
    verdictText({ cases: 8, savesBefore: 3, savesAfter: 3 }),
    verdictText({ cases: 8, savesBefore: 3, savesAfter: 5 }),
    ...Object.values(CONFIRMATIONS).flatMap(Object.values),
    ...Object.values(NOTICES).flatMap(Object.values),
  ];
}

/** The visible text of a page: tags, comments and scripts stripped, plus aria-labels. */
function pageStrings(file) {
  const html = readFileSync(new URL(`../${file}`, import.meta.url), 'utf8');
  const labels = [...html.matchAll(/aria-label="([^"]+)"/g)].map((match) => match[1]);
  const text = html
    .replace(/<!--[\s\S]*?-->/g, ' ')
    .replace(/<(script|style)[\s\S]*?<\/\1>/g, ' ')
    .replace(/<svg[\s\S]*?<\/svg>/g, ' ')
    .replace(/<[^>]*>/g, '\n')
    .split('\n')
    .map((line) => line.replace(/\s+/g, ' ').trim())
    .filter(Boolean);
  return [...text, ...labels];
}

/** The strings the UI modules can show. */
function moduleStrings() {
  const crash = (code) => toastForEvents(new Float32Array([EventKind.Crash, code, 0, 0, 0]));
  const stunt = (kind, code, reason) =>
    stuntToastForEvents(new Float32Array([kind, code, reason, 0, 0]));
  return [
    toastForEvents(new Float32Array([EventKind.Save, 1, 14, 3, 3])),
    toastForEvents(new Float32Array([EventKind.CheckpointReached, 0, 0, 0, 0])),
    toastForEvents(new Float32Array([EventKind.Finished, 0, 0, 0, 0])),
    ...Object.values(CrashCode)
      .filter((code) => typeof code === 'number')
      .map(crash),
    BACK_IN_BOUNDS_TEXT,
    NO_AIR_TEXT,
    ...Object.values(STUNT_NAME),
    stunt(StuntEvent.Refused, 3, RefusedReason.NotEnoughAir),
    stunt(StuntEvent.Refused, 3, RefusedReason.LandingBlocked),
    stunt(StuntEvent.Refused, 3, RefusedReason.NotEnoughTime),
    ...[44, 333, 222, 24, 342].map((chain) =>
      stuntToastForEvents(new Float32Array([StuntEvent.Landed, 4, 3.8, 6.3, chain])),
    ),
    stunt(StuntEvent.Aborted, 3, RefusedReason.ControlLost),
    ...Object.values(HOP_BLOCKED_TEXT),
    ...Object.values(MODE_TEXT),
    'hop ready in 1 s',
    MOTION_HINT_TEXT,
    SWIPE_HINT_TEXT,
    'Motion stunts: on',
    'Motion stunts: off',
    approachHintText(60),
    tooSlowWarning(new Float32Array([16, 1, 10, 0, 0])),
    'respawning',
    nozzleWhoText(ControllerCode.Ai),
    nozzleWhoText(ControllerCode.Pd),
    savesText(3),
    ...ARENAS.map(arenaName),
    ...ARENAS.map((kind) => `${arenaName(kind)}: test landings`),
    '8 checkpoints \u00b7 5 stages',
    'From 2M to 60M steps.',
    'All stages',
    'Sideways travel is not shown.',
    'Same drives, so cars overlap.',
    'after 60M steps',
    changeText(0.59, 0.64, 200, '2M'),
    changeText(0.995, 0.995, 200, '2M'),
    changeText(37 / 64, 40 / 64, 64, '2M', true),
    'Full scale. 200 drops each.',
    'Best: 48M',
    'Highest: 48M',
    'Crashed, all stages: 12',
    'Source',
    'With and without the AI',
    'Autopilot alone',
    'Autopilot with the AI',
    'The released model, not these eight.',
    'Tested on 1,000 other drops.',
    'No test results found.',
    'Landed this round, of 8',
    ...Object.values(panelCountsText(38, 64, 12)),
    PANEL_STARTING_TEXT,
    PANEL_FAILED_TEXT,
    'Camera: all cars',
    'Camera: leading car',
    'Out of lives - 12 saves',
    ...learningStrings(),
  ].filter((text) => typeof text === 'string' && text !== '');
}

/** Words in a sentence: tokens with a letter or digit ("/" and "-" do not count). */
function wordCount(sentence) {
  return sentence.split(/\s+/).filter((token) => /[\p{L}\p{N}]/u.test(token)).length;
}

/** A string cut into sentences. */
function sentences(text) {
  return text.split(/(?<=[.!?])\s+/).filter(Boolean);
}

const all = [...pageStrings('index.html'), ...pageStrings('viewer.html'), ...moduleStrings()];

test('every visible string, listed', (t) => {
  t.diagnostic(`${all.length} strings:\n${all.map((text) => `  ${text}`).join('\n')}`);
  assert.ok(all.length > 40);
});

test(`no sentence is over ${MAX_WORDS} words`, () => {
  const long = all.flatMap(sentences).filter((sentence) => wordCount(sentence) > MAX_WORDS);
  assert.deepEqual(long, []);
});

test('toasts have no exclamation mark and no g number', () => {
  const toasts = moduleStrings();
  for (const text of toasts) {
    assert.doesNotMatch(text, /!/, text);
    assert.doesNotMatch(text, /\d\s*g\b/, text);
    assert.doesNotMatch(text, /\bkg\b/, text);
  }
});

test('the sharing disclosure is one sentence', () => {
  assert.equal(sentences(DISCLOSURE).length, 1);
});

test('the removed help blocks and copy are gone', () => {
  const text = all.join('\n');
  assert.doesNotMatch(text, /How it works/i);
  assert.doesNotMatch(text, /Each row of cars/);
  assert.doesNotMatch(text, /Click a title/);
});

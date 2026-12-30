// Checks the wasm Practice API (docs/contracts/play-moments.md): it takes a real crash
// moment, practises a few episodes at a time and reports where it stands.
// It loads the wasm build from web/src/wasm, so run `npm run wasm` first.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { Practice, crashFromADrop, newGame, policyJson } from './load-wasm.mjs';

const progressOf = (practice) => JSON.parse(practice.progress());

function newPractice() {
  return new Practice(policyJson, policyJson, 1n);
}

test('with no moment there is nothing to practise', () => {
  const practice = newPractice();

  assert.equal(practice.step(), false);
  assert.equal(practice.take_policy(), undefined);
  assert.equal(progressOf(practice).tries, 0);
});

test('a crash moment is counted once and practised step by step', () => {
  const practice = newPractice();
  const moment = crashFromADrop(newGame());

  practice.add_moment(moment);
  practice.add_moment(moment);
  const more = practice.step();

  const progress = progressOf(practice);
  assert.equal(more, true);
  assert.equal(progress.practised + progress.held_out, 1);
  assert.equal(progress.accepted, 0);
  assert.equal(progress.ordinary_saves_now, null, 'not all ordinary starts are flown yet');
  assert.deepEqual(Object.keys(progress).sort(), [
    'accepted',
    'held_out',
    'held_out_cases',
    'held_out_saves_before',
    'held_out_saves_now',
    'ordinary_cases',
    'ordinary_saves_before',
    'ordinary_saves_now',
    'practised',
    'tries',
  ]);
});

test('a refused moment or policy throws, naming the problem', () => {
  const practice = newPractice();
  const moment = JSON.parse(crashFromADrop(newGame()));

  assert.throws(() => practice.add_moment(JSON.stringify({ ...moment, course: 'moon' })), /course/);
  assert.throws(() => new Practice(policyJson, '{}', 1n), /policy\.json/);
});

// Checks the wasm play-moment API (docs/contracts/play-moments.md): a crash that followed
// an upset gives its moment once, and `moment_id` checks and names it.
// It loads the wasm build from web/src/wasm, so run `npm run wasm` first.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { momentId, newGame } from './load-wasm.mjs';

const NO_INPUT = new Uint8Array(4);

/** Runs drop tests with the thrusters off until one ends in a crash with a moment. */
function crashFromADrop(game) {
  game.set_controller('off');
  for (let seed = 0n; seed < 20n; seed += 1n) {
    game.drop_test(seed);
    for (let tick = 0; tick < 600; tick += 1) {
      game.tick(NO_INPUT);
      if (game.is_crashed()) {
        const moment = game.take_crash_moment();
        if (moment !== undefined) return moment;
        break;
      }
    }
  }
  return assert.fail('no drop test ended in a crash');
}

test('a crash after an upset gives its moment once, as JSON with a stable id', () => {
  const game = newGame();

  const text = crashFromADrop(game);

  const moment = JSON.parse(text);
  assert.equal(moment.v, 1);
  assert.equal(moment.course, 'flat');
  assert.equal(moment.mode, 'realistic');
  assert.match(momentId(text), /^[0-9a-f]{16}$/);
  assert.equal(momentId(JSON.stringify(moment, null, 2)), momentId(text));
  assert.equal(game.take_crash_moment(), undefined);
});

test('moment_id throws, naming the field, on a moment it refuses', () => {
  const moment = JSON.parse(crashFromADrop(newGame()));

  assert.throws(() => momentId(JSON.stringify({ ...moment, course: 'moon' })), /course/);
  assert.throws(() => momentId(JSON.stringify({ ...moment, player: 'someone' })), /player/);
});

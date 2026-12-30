// The gamepad in the pause menu (src/ui/gamepad.ts) with a stand-in pad. Plain Node.
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createGamepad, pollGamepad, readGamepad } from '../src/ui/gamepad.ts';
import { PadButton } from '../src/ui/gamepad-map.ts';
import { BUTTON_HOP } from '../src/ui/keyboard.ts';

let pressed = [];
let stickY = 0;
globalThis.window = { addEventListener() {} };
Object.defineProperty(globalThis.navigator, 'getGamepads', {
  value: () => [
    {
      connected: true,
      mapping: 'standard',
      axes: [0, stickY, 0, 0],
      buttons: Array.from({ length: 17 }, (_, index) => ({
        pressed: pressed.includes(index),
        value: pressed.includes(index) ? 1 : 0,
      })),
    },
  ],
});

function setup() {
  pressed = [];
  stickY = 0;
  const log = [];
  const menu = { open: true };
  const pad = createGamepad({
    onStunt: () => log.push('stunt'),
    onPause: () => log.push('pause'),
    inMenu: () => menu.open,
    onMenu: (move) => log.push(move),
  });
  const poll = (buttons, y = 0) => {
    pressed = buttons;
    stickY = y;
    pollGamepad(pad);
  };
  const buttonsNow = () => {
    const out = { throttle: 0, steer: 0, buttons: 0 };
    readGamepad(pad, out);
    return out.buttons;
  };
  return { log, menu, poll, buttonsNow };
}

test('the d-pad and the left stick move, A chooses, B goes back, once per press', () => {
  const { log, poll } = setup();

  poll([PadButton.DpadDown]);
  poll([PadButton.DpadDown]);
  poll([], -1);
  poll([PadButton.A]);
  poll([PadButton.B]);
  poll([PadButton.LeftBumper]);
  poll([PadButton.Start]);

  assert.deepEqual(log, ['next', 'previous', 'choose', 'back', 'pause']);
});

test('the A that chose Resume does not hop until pressed again', () => {
  const { menu, poll, buttonsNow } = setup();
  poll([PadButton.A]);

  menu.open = false;
  poll([PadButton.A]);
  assert.equal(buttonsNow(), 0);

  poll([]);
  poll([PadButton.A]);
  assert.equal(buttonsNow(), BUTTON_HOP);
});

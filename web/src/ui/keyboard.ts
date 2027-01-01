// Turns the keyboard into the 4-byte InputFrame the wasm Game expects (SPEC §11.3).
// It only remembers which keys are held; the game loop asks for a frame each tick.
// Layout of a frame: [throttle i8, steer i8, buttons low byte, buttons high byte].

/** Full scale of the throttle and steer bytes. */
const FULL_SCALE = 127;

// Arrows only: A S D F are the stunt keys (game/stunt-requests.ts).
const THROTTLE_KEYS = ['ArrowUp'];
const BRAKE_KEYS = ['ArrowDown'];
const STEER_LEFT_KEYS = ['ArrowLeft'];
const STEER_RIGHT_KEYS = ['ArrowRight'];
const HOP_KEYS = ['Space'];
const BOOST_KEYS = ['ShiftLeft', 'ShiftRight'];
// R respawns; the key card does not list it.
const RESET_KEYS = ['KeyR'];
/** The stunt keys, listed here so the page does not act on them (find-in-page, scrolling). */
const STUNT_KEY_CODES = ['KeyA', 'KeyS', 'KeyD', 'KeyF'];

/**
 * Button bits, matching the BUTTON_* constants in crates/nl-rules/src/input.rs.
 * layout-check.ts checks them against the wasm build at start-up.
 */
export const BUTTON_HOP = 1 << 0;
export const BUTTON_BOOST = 1 << 1;
/** Chaos knock: the sim still has it, but the game no longer binds a key to it. */
export const BUTTON_CHAOS = 1 << 2;
export const BUTTON_RESET = 1 << 3;
/** Bit of the first manual nozzle button; nozzle `i` uses this bit + `i` (SPEC §11.3). */
export const FIRST_MANUAL_NOZZLE_BIT = 4;
/** Nozzles the keys 1–0 can fire; layout-check.ts checks it against the wasm nozzle count. */
export const MANUAL_NOZZLE_COUNT = 10;

/** Each button bit and the keys that press it. */
const BUTTON_KEYS: { bit: number; keys: string[] }[] = [
  { bit: BUTTON_HOP, keys: HOP_KEYS },
  { bit: BUTTON_BOOST, keys: BOOST_KEYS },
  { bit: BUTTON_RESET, keys: RESET_KEYS },
];
// Keys 1, 2, … 9, 0 fire nozzles 0 to 9 (the sim only listens under Manual).
for (let nozzle = 0; nozzle < MANUAL_NOZZLE_COUNT; nozzle += 1) {
  const key = `Digit${(nozzle + 1) % 10}`;
  BUTTON_KEYS.push({ bit: 1 << (FIRST_MANUAL_NOZZLE_BIT + nozzle), keys: [key] });
}

/** Every held key this module handles, so the page does not scroll on arrows or Space. */
const HANDLED_KEYS = [
  ...THROTTLE_KEYS,
  ...BRAKE_KEYS,
  ...STEER_LEFT_KEYS,
  ...STEER_RIGHT_KEYS,
  ...HOP_KEYS,
  ...BOOST_KEYS,
  ...RESET_KEYS,
  ...STUNT_KEY_CODES,
  // The performance overlay, not the browser's find-in-page.
  'F3',
  // H folds and unfolds the key card.
  'KeyH',
];

/** Keys that are currently held down, by `KeyboardEvent.code`. */
const heldKeys = new Set<string>();

/**
 * Button bits pressed since the last frame. A quick tap can go down and up between two
 * ticks on a slow frame; remembering the press makes sure the game still sees it.
 */
let tappedButtons = 0;

/** One-shot actions for single key presses (e.g. M toggles the mode), by key code. */
const pressActions = new Map<string, () => void>();

/** Runs `action` once each time `code` is pressed (holding the key does not repeat it). */
export function onKeyPress(code: string, action: () => void): void {
  pressActions.set(code, action);
}

/** Starts listening to the keyboard. Call once at start-up. */
export function startKeyboard(target: Window): void {
  target.addEventListener('keydown', (event) => {
    // Browsers often never send keyup for keys pressed during a Cmd/Ctrl/Alt shortcut,
    // so drop everything rather than risk a key that stays held forever.
    if (event.metaKey || event.ctrlKey || event.altKey) {
      heldKeys.clear();
      return;
    }
    if (HANDLED_KEYS.includes(event.code)) {
      event.preventDefault();
    }
    heldKeys.add(event.code);
    for (const button of BUTTON_KEYS) {
      if (button.keys.includes(event.code)) {
        tappedButtons |= button.bit;
      }
    }
    if (!event.repeat) {
      pressActions.get(event.code)?.();
    }
  });
  target.addEventListener('keyup', (event) => {
    heldKeys.delete(event.code);
  });
  // Letting go of every key when the tab loses focus stops the car "sticking" on.
  target.addEventListener('blur', () => {
    heldKeys.clear();
  });
}

/** The frame handed to the game each tick; reused so no memory is allocated per tick. */
const frame = new Uint8Array(4);
/** The same bytes seen as signed numbers, for throttle and steer. */
const frameSigned = new Int8Array(frame.buffer);

/** True while any manual nozzle key (1 to 0) is held. */
export function isNozzleKeyHeld(): boolean {
  for (let nozzle = 0; nozzle < MANUAL_NOZZLE_COUNT; nozzle += 1) {
    if (heldKeys.has(`Digit${(nozzle + 1) % 10}`)) {
      return true;
    }
  }
  return false;
}

/** Builds the input frame for the next tick from the keys held right now. */
export function readInputFrame(): Uint8Array {
  frameSigned[0] = axis(THROTTLE_KEYS, BRAKE_KEYS);
  // Positive steer is left, matching the sim's yaw sign (SPEC §4).
  frameSigned[1] = axis(STEER_LEFT_KEYS, STEER_RIGHT_KEYS);
  let buttons = tappedButtons;
  tappedButtons = 0;
  for (const button of BUTTON_KEYS) {
    if (isAnyHeld(button.keys)) {
      buttons |= button.bit;
    }
  }
  // Bytes 2 and 3 are the buttons, little-endian.
  frame[2] = buttons & 0xff;
  frame[3] = buttons >> 8;
  return frame;
}

/** +127 if a "positive" key is held, -127 if a "negative" one is, 0 for both or neither. */
function axis(positiveKeys: string[], negativeKeys: string[]): number {
  const positive = isAnyHeld(positiveKeys);
  const negative = isAnyHeld(negativeKeys);
  if (positive === negative) {
    return 0;
  }
  return positive ? FULL_SCALE : -FULL_SCALE;
}

function isAnyHeld(keys: string[]): boolean {
  return keys.some((key) => heldKeys.has(key));
}

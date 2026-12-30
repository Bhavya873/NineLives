// Gamepad support: polled once per frame with navigator.getGamepads(). It adds throttle,
// steer, HOP and BOOST to the tick's input and fires stunts and pause on button presses.
// While a menu is up it moves through the menu instead.
// The mapping itself is in gamepad-map.ts. No vibration.
import type { StuntCodeValue } from '../game/stunt-requests.ts';
import { BUTTON_BOOST, BUTTON_HOP } from './keyboard.ts';
import type { AnalogInput } from './input-merge.ts';
import {
  heldButtons,
  MENU_MOVES,
  menuHeld,
  type MenuMove,
  newlyPressed,
  PAD_STUNT_BUTTONS,
  padAxes,
  PadButton,
  type PadSnapshot,
} from './gamepad-map.ts';

/** Buttons read per poll: everything up to and including Start. */
const BUTTONS_READ = PadButton.Start + 1;

/** What the gamepad does when a button goes down. */
interface PadActions {
  onStunt: (code: StuntCodeValue) => void;
  onPause: () => void;
  /** True while the pad should move through a menu rather than drive. */
  inMenu: () => boolean;
  onMenu: (move: MenuMove) => void;
}

/** The pad's last poll. */
interface PadState {
  throttle: number;
  steer: number;
  /** HOP and BOOST held at the last poll. */
  buttons: number;
  /** HOP or BOOST pressed since the last tick read them. */
  tapped: number;
  previousHeld: boolean[];
  previousMenu: boolean[];
  /** A or B was used in a menu and is still down, so it must not hop or boost. */
  awaitRelease: boolean;
  actions: PadActions;
}

/** Starts the gamepad. Marks `<html data-gamepad="on">` while one is plugged in. */
export function createGamepad(actions: PadActions): PadState {
  window.addEventListener('gamepadconnected', () => {
    document.documentElement.dataset['gamepad'] = 'on';
  });
  window.addEventListener('gamepaddisconnected', () => {
    delete document.documentElement.dataset['gamepad'];
  });
  return {
    throttle: 0,
    steer: 0,
    buttons: 0,
    tapped: 0,
    previousHeld: [],
    previousMenu: [],
    awaitRelease: false,
    actions,
  };
}

/** The first connected pad with the standard layout, or null. */
function findStandardPad(): Gamepad | null {
  const pads = navigator.getGamepads?.() ?? [];
  for (const pad of pads) {
    if (pad?.connected && pad.mapping === 'standard') {
      return pad;
    }
  }
  return null;
}

/** Drives the menu: each newly pushed direction or button is one move. Start still pauses. */
function pollMenu(state: PadState, pad: PadSnapshot, startPressed: boolean): void {
  state.throttle = 0;
  state.steer = 0;
  state.buttons = 0;
  state.tapped = 0;
  state.awaitRelease = true;
  const held = menuHeld(pad);
  const pressed = newlyPressed(state.previousMenu, held);
  state.previousMenu = held;
  if (startPressed) {
    state.actions.onPause();
    return;
  }
  for (const index of pressed) {
    state.actions.onMenu(MENU_MOVES[index] as MenuMove);
  }
}

/** HOP and BOOST as held now, ignoring a press that was used up in a menu. */
function driveButtons(state: PadState, held: boolean[]): number {
  if (!held[PadButton.A] && !held[PadButton.B]) {
    state.awaitRelease = false;
  }
  if (state.awaitRelease) {
    return 0;
  }
  return (held[PadButton.A] ? BUTTON_HOP : 0) | (held[PadButton.B] ? BUTTON_BOOST : 0);
}

/** Reads the pad once. Call once per rendered frame. */
export function pollGamepad(state: PadState): void {
  const pad: PadSnapshot | null = findStandardPad();
  if (!pad) {
    state.throttle = 0;
    state.steer = 0;
    state.buttons = 0;
    state.previousHeld = [];
    state.previousMenu = [];
    return;
  }
  const held = heldButtons(pad, BUTTONS_READ);
  const pressed = newlyPressed(state.previousHeld, held);
  state.previousHeld = held;
  if (state.actions.inMenu()) {
    pollMenu(state, pad, pressed.includes(PadButton.Start));
    return;
  }
  // Remembered outside the menu too, so a button held while pausing is not a menu press.
  state.previousMenu = menuHeld(pad);
  const axes = padAxes(pad);
  state.throttle = axes.throttle;
  state.steer = axes.steer;
  state.buttons = driveButtons(state, held);
  for (const button of pressed) {
    const stunt = PAD_STUNT_BUTTONS[button];
    if (stunt !== undefined) {
      state.actions.onStunt(stunt);
    }
    if (button === PadButton.A) {
      state.tapped |= BUTTON_HOP;
    } else if (button === PadButton.B) {
      state.tapped |= BUTTON_BOOST;
    } else if (button === PadButton.Start) {
      state.actions.onPause();
    }
  }
}

/** Adds the pad's last poll to the tick's input. */
export function readGamepad(state: PadState, out: AnalogInput): void {
  out.throttle = state.throttle;
  out.steer = state.steer;
  out.buttons |= state.buttons | state.tapped;
  state.tapped = 0;
}

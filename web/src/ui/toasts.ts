// Event toasts at the top of the message stack (SPEC §11.5): "Saved" after a jump, "Crashed: <cause>",
// "Out of air" and "Back in bounds". It turns drained sim events into short messages (a word or
// four, no numbers), each with a tone the page colours; it never touches physics.
import { FLOATS_PER_EVENT } from '../wasm-bridge/sim-events.ts';
import { CrashCode, EventKind } from '../wasm/nl_wasm.js';

/** How long a success or neutral toast stays on screen, fade included. */
const TOAST_SHOW_MS = 1400;
/** Danger toasts (crashes, out of air) stay longer so the cause can be read. */
const DANGER_SHOW_MS = 2000;
/** The fade-out at the end of a toast; matches `toast-out` in game.css. */
const TOAST_FADE_MS = 200;

/** What a toast is about: saves and stunts are success, crashes and no air danger, the rest neutral. */
export type ToastTone = 'success' | 'danger' | 'neutral';

/** One toast: its words and its tone. */
export interface ToastMessage {
  text: string;
  tone: ToastTone;
}

/** What a CRASH toast says about the cause, by wasm `CrashCode` value. */
const CRASH_CAUSE_TEXT: Record<number, string> = {
  [CrashCode.HardImpact]: 'hit too hard',
  [CrashCode.UpsideDown]: 'landed on the roof',
  [CrashCode.Stuck]: 'stuck on its side',
};

/** Said when the car flew out of the world: a free respawn, no life lost (game/main.ts). */
export const BACK_IN_BOUNDS_TEXT = 'Back in bounds';
/** Said when the tank runs dry. */
export const NO_AIR_TEXT = 'Out of air';

/** The toast element and when it should disappear. */
interface Toasts {
  /** The centre element the text goes in. */
  element: HTMLElement;
  /** When to hide it, in `performance.now()` milliseconds. */
  hideAtMs: number;
  /**
   * Whether "no air" may show again. It re-arms only once the tank is full, so air
   * hovering around the empty mark does not flash the toast over and over.
   */
  noAirArmed: boolean;
}

/** Starts with nothing showing. */
export function createToasts(element: HTMLElement): Toasts {
  element.hidden = true;
  return { element, hideAtMs: 0, noAirArmed: true };
}

/**
 * The toast for a batch of drained events, or null if none deserves one. When several
 * do, the last one wins (a crash after a save is the news). The tone comes from the
 * kind of event, never from the words.
 */
export function toastForEvents(events: Float32Array): ToastMessage | null {
  let message: ToastMessage | null = null;
  for (let start = 0; start < events.length; start += FLOATS_PER_EVENT) {
    const kind = events[start];
    if (kind === EventKind.Save) {
      message = { text: 'Saved', tone: 'success' };
    } else if (kind === EventKind.Crash) {
      message = crashToast(events[start + 1] ?? 0);
    } else if (kind === EventKind.CheckpointReached) {
      message = { text: 'Checkpoint', tone: 'neutral' };
    } else if (kind === EventKind.Finished) {
      message = { text: 'Finished', tone: 'neutral' };
    }
  }
  return message;
}

/** The toast for a crash event with this wasm `CrashCode`. Out of bounds is a free respawn. */
function crashToast(code: number): ToastMessage {
  if (code === CrashCode.OutOfBounds) {
    return { text: BACK_IN_BOUNDS_TEXT, tone: 'neutral' };
  }
  const cause = CRASH_CAUSE_TEXT[code];
  return { text: cause ? `Crashed: ${cause}` : 'Crashed', tone: 'danger' };
}

/** Shows `message` from `nowMs` (a danger toast longer), replacing any toast showing. */
export function showToast(toasts: Toasts, message: ToastMessage, nowMs: number): void {
  const { element } = toasts;
  // Hide and re-show so the pop-in plays again when one toast replaces another.
  element.hidden = true;
  void element.offsetWidth;
  element.textContent = message.text;
  element.dataset['tone'] = message.tone;
  delete element.dataset['leaving'];
  element.hidden = false;
  toasts.hideAtMs = nowMs + (message.tone === 'danger' ? DANGER_SHOW_MS : TOAST_SHOW_MS);
}

/**
 * Shows "no air" when the sim says the tank has run out, unless another toast is
 * showing (a save or crash is bigger news). `airFraction` re-arms it once the tank is full.
 */
export function showNoAirIfNew(
  toasts: Toasts,
  outOfAir: boolean,
  airFraction: number,
  nowMs: number,
): void {
  if (airFraction >= 1) {
    toasts.noAirArmed = true;
  }
  if (outOfAir && toasts.noAirArmed && toasts.element.hidden) {
    showToast(toasts, { text: NO_AIR_TEXT, tone: 'danger' }, nowMs);
    toasts.noAirArmed = false;
  }
}

/** Starts the fade-out near the end of a toast's time, and hides it once the time is up. */
export function updateToasts(toasts: Toasts, nowMs: number): void {
  if (toasts.element.hidden) {
    return;
  }
  if (nowMs >= toasts.hideAtMs) {
    toasts.element.hidden = true;
  } else if (nowMs >= toasts.hideAtMs - TOAST_FADE_MS) {
    toasts.element.dataset['leaving'] = 'true';
  }
}

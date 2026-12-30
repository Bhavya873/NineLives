// The words of the learning section, kept apart from the page so plain Node can check them.
// A replay starts where a crash started but has no driver input, so no text calls it a copy.
import type { HeldOutTest, PanelState, PracticeState } from './panel-state.ts';

/** The one sentence beside the sharing switch: every field of a moment (the contract). */
export const SHARING_SENTENCE =
  'Sends each new crash: car position, tilt, speed, spin, air, wind, air mode, course and game version.';

/** The two actions that ask before acting. */
export const CONFIRMATIONS = {
  reset: { question: 'Reset to the original AI?', yes: 'Reset', no: 'Keep it' },
  delete: { question: 'Delete all saved crashes?', yes: 'Delete', no: 'Keep them' },
} as const;

/** Which action is being asked about. */
export type ConfirmKind = keyof typeof CONFIRMATIONS;

/** What is said after an action, by whether it worked. */
export const NOTICES = {
  reset: { done: 'Original AI is back.', failed: 'Stored AI copy not deleted.' },
  delete: { done: 'Saved crashes deleted.', failed: 'Could not delete. Try again.' },
} as const;

/** How many crashes are saved, or why that is unknown. */
export function crashCountText(saved: PanelState['savedCrashes']): string {
  if (saved === 'loading') {
    return 'Counting saved crashes';
  }
  if (saved === 'unavailable') {
    return 'This browser blocks saving crashes';
  }
  if (saved === 0) {
    return 'No crashes saved yet';
  }
  return saved === 1 ? '1 crash saved' : `${saved} crashes saved`;
}

/** What practice has done so far. */
export function practiceText(practice: PracticeState & { kind: 'on' }): string {
  if (practice.running) {
    return 'AI is practising now';
  }
  if (practice.practised === 0) {
    return 'No practice yet';
  }
  const crashes = practice.practised === 1 ? 'crash' : 'crashes';
  return `AI practised on ${practice.practised} ${crashes}`;
}

/** Saves out of the held-out replays. */
export function scoreText(saves: number, test: HeldOutTest): string {
  return `${saves} of ${test.cases}`;
}

/** Whether the player's AI saves more than the original. */
export function verdictText({ savesBefore, savesAfter }: HeldOutTest): string {
  const gained = savesAfter - savesBefore;
  return gained > 0 ? `${gained} more than before` : 'No improvement yet';
}

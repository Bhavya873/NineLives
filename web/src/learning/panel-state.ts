// What the pause menu's learning section shows. The learner fills in `PracticeState`; the
// rest comes from the moment store and the sharing choice.

/** Replays of saved crashes the AI never practised on (held out), and how many it saved. */
export interface HeldOutTest {
  cases: number;
  /** Saved by the original AI. */
  savesBefore: number;
  /** Saved by the player's AI now. */
  savesAfter: number;
}

/** What the learner reports. */
export type PracticeState =
  /** Practice is switched off or not connected: nothing about it is shown. */
  | { kind: 'off' }
  | {
      kind: 'on';
      running: boolean;
      /** Saved crashes practised so far. */
      practised: number;
      /** True once the AI differs from the original, so there is something to reset. */
      policyChanged: boolean;
      /** Null until the first test has run. */
      test: HeldOutTest | null;
    };

/** Everything the section draws. */
export interface PanelState {
  savedCrashes: number | 'loading' | 'unavailable';
  practice: PracticeState;
  /** `hidden`: there is no server to share with. */
  sharing: 'hidden' | 'off' | 'on';
}

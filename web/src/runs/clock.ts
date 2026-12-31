// The page's one clock. The 3D view, plots, events and readout all draw the step it says.

/** The simulator's physics rate (docs/recording.md): step k ends at k / 120 s. */
export const STEPS_PER_S = 120;

export class Clock {
  step = 1;
  end = 1;
  playing = false;
  /** Simulated seconds per real second. */
  rate = 1;
  /** Steps owed to playback but not yet a whole one. */
  private carry = 0;
  private readonly changed: () => void;

  constructor(changed: () => void) {
    this.changed = changed;
  }

  get seconds(): number {
    return this.step / STEPS_PER_S;
  }

  /** A new recording of `end` steps, paused at `step`. */
  load(end: number, step: number): void {
    this.end = Math.max(1, end);
    this.seek(step);
    this.pause();
  }

  seek(step: number): void {
    this.step = Math.min(this.end, Math.max(1, Math.round(step)));
    this.carry = 0;
    this.changed();
  }

  nudge(by: number): void {
    this.playing = false;
    this.seek(this.step + by);
  }

  play(): void {
    if (this.step >= this.end) this.step = 1;
    this.playing = true;
    this.carry = 0;
    this.changed();
  }

  pause(): void {
    this.playing = false;
    this.changed();
  }

  toggle(): void {
    if (this.playing) this.pause();
    else this.play();
  }

  /** Plays on by `elapsed_s` of real time, stopping at the end. */
  advance(elapsed_s: number): void {
    if (!this.playing) return;
    this.carry += elapsed_s * this.rate * STEPS_PER_S;
    const whole = Math.floor(this.carry);
    if (whole < 1) return;
    this.carry -= whole;
    this.step = Math.min(this.end, this.step + whole);
    if (this.step === this.end) this.playing = false;
    this.changed();
  }
}

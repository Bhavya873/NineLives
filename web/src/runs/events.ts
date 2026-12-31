// The moments of a run worth jumping to.
import type { RecordedEvent, Run } from './data.ts';
import { tiltDeg, valuesAt } from './series.ts';

export interface Moment {
  name: string;
  step: number;
}

/** How far apart two runs of one seed must be before they count as having parted. */
export const PART_DISTANCE_M = 0.1;
export const PART_TILT_DEG = 2;

const RULE_NAMES: Record<string, string> = {
  AirborneStart: 'Airborne',
  AirborneEnd: 'Wheel down',
  UpsetStart: 'Upset',
  Save: 'Save',
  Scrape: 'Scrape',
  HardLanding: 'Hard landing',
  Crash: 'Crash',
};

function ruleName({ event }: RecordedEvent): string {
  const kind = typeof event === 'string' ? event : (Object.keys(event)[0] ?? '');
  const name = RULE_NAMES[kind] ?? kind;
  const cause = typeof event === 'string' ? undefined : event.Crash?.cause;
  return typeof cause === 'string' ? `${name}: ${cause.replaceAll('_', ' ')}` : name;
}

/** The first step at which the two runs are no longer in the same place. */
function partStep(run: Run, ghost: Run): number | null {
  for (let step = 1; step <= Math.min(run.steps, ghost.steps); step += 1) {
    const a = valuesAt(run, 'position_m', step)!;
    const b = valuesAt(ghost, 'position_m', step)!;
    const apart_m = Math.hypot(...a.map((value, axis) => value - b[axis]!));
    const apart_deg = Math.abs(tiltDeg(run, step)! - tiltDeg(ghost, step)!);
    if (apart_m > PART_DISTANCE_M || apart_deg > PART_TILT_DEG) return step;
  }
  return null;
}

/** The first of each recorded rules event, where the AI took over, where the run parts from
 * the other one and where it ends, in time order. */
export function moments(run: Run, ghost: Run | null): Moment[] {
  const found = new Map<string, number>();
  for (const event of run.events) {
    const name = ruleName(event);
    if (!found.has(name)) found.set(name, event.step);
  }
  const ai = run.ai_in_control.indexOf(1);
  if (ai >= 0) found.set('AI takes over', ai + 1);
  const parted = ghost && partStep(run, ghost);
  if (parted) found.set('Runs part', parted);
  found.set('End', run.steps);
  return [...found].map(([name, step]) => ({ name, step })).sort((a, b) => a.step - b.step);
}

/** The index of the last moment at or before `step`, or -1. */
export function momentAt(list: Moment[], step: number): number {
  return list.filter((moment) => moment.step <= step).length - 1;
}

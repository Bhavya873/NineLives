// Test results the viewer shows that curve.json does not hold. Every number is copied from a
// committed file under results/; tests-node/viewer-results.test.mjs reads those files and
// fails if a number here differs.
import type { CurveFile } from './curve.ts';
import type { StageTab } from './showcase.ts';

export const OBSTACLE_SOURCE = 'results/flight-r5_2026-11/viewer_landing_rates.json';
export const OBSTACLE_DROPS = 64;
/** Cars landed on the obstacle arena by each checkpoint, keyed by its policy hash. */
export const OBSTACLE_LANDED: Record<string, number> = {
  '8c2168d70f6b78fe': 37,
  ed2dd4ade9465575: 38,
  '0e17e3f0aa15087e': 38,
  '95a56a491a3b681e': 37,
  '0ab5746a0886ea62': 39,
  '8be92ba20eac7f4f': 37,
  '8757abb58a25ec66': 39,
  '0682162da9f82e74': 40,
};

export const AUTOPILOT_SOURCE = 'results/flight-r5_2026-11/seeds_4000000/r5.json';
export const AUTOPILOT_DROPS = '1,000';
/** Success rates of the plain autopilot alone and with the shipped AI, on the same drops. */
export const AUTOPILOT: Partial<Record<StageTab, { alone: number; withAi: number }>> = {
  A: { alone: 0.816, withAi: 0.83 },
  B: { alone: 0.996, withAi: 0.996 },
  D: { alone: 0.997, withAi: 0.997 },
  F: { alone: 0.488, withAi: 0.66 },
};

/** `curve` with the obstacle arena added as the stage `arena`, for the checkpoints whose
 * results are known. */
export function withObstacles(curve: CurveFile): CurveFile {
  return {
    ...curve,
    checkpoints: curve.checkpoints.map((entry) => {
      const landed = OBSTACLE_LANDED[entry.policy_hash ?? ''];
      return landed === undefined
        ? entry
        : {
            ...entry,
            stages: { ...entry.stages, arena: { success_rate: landed / OBSTACLE_DROPS } },
          };
    }),
  };
}

/** A rate as a percentage, keeping one decimal where the file has one: "99.5%", "59%". */
export function percentText(rate: number): string {
  return `${Number((rate * 100).toFixed(1))}%`;
}

/** Whether two success rates, each over `drops` drops, differ by more than chance would
 * explain. Rule: a two-proportion z test at 95%, |a - b| > 1.96 * sqrt(2p(1 - p) / drops)
 * with p the mean of the two. The checkpoints fly the same drops, but the files keep only
 * totals, so the drops are treated as independent; that errs towards calling it chance. */
export function beyondChance(a: number, b: number, drops: number): boolean {
  const mean = (a + b) / 2;
  return Math.abs(a - b) > 1.96 * Math.sqrt((2 * mean * (1 - mean)) / drops);
}

/** The difference between the first checkpoint (at `since` training steps) and the last, and
 * nothing about why. With `inCars` the difference is counted in cars of `drops`. */
export function changeText(
  first: number,
  last: number,
  drops: number,
  since: string,
  inCars = false,
): string {
  const difference = inCars
    ? Math.round((last - first) * drops)
    : Number(((last - first) * 100).toFixed(1));
  if (difference === 0) {
    return `Same as at ${since}.`;
  }
  const size = Math.abs(difference);
  const up = difference > 0;
  const what = inCars
    ? `${size} ${up ? 'more' : 'fewer'} ${size === 1 ? 'car' : 'cars'} of ${drops}.`
    : `${size} ${size === 1 ? 'point' : 'points'} ${up ? 'higher' : 'lower'} than at ${since}.`;
  return beyondChance(first, last, drops) ? what : `${what} Small enough to be chance.`;
}

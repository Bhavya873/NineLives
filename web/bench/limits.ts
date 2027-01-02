// The limits MuJoCo has to meet in the browser, fixed before measuring, and how a
// measurement is judged against them. Used by the bench page and the measuring script.
import { WASM_GZIP_BUDGET_BYTES } from '../src/shared/wasm-budget.ts';

export const LIMITS = {
  /** A car needs 120 physics steps for each simulated second, so this many per second. */
  stepsPerSPerCar: 120,
  /** 60 frames a second, with 1 allowed for counting. */
  framesPerS: 59,
  /** The 95th percentile of the time spent on a frame's update and drawing, in ms. */
  frameWorkP95Ms: 16.7,
  /** The same for a phone: 30 frames a second, with 1 allowed for counting. */
  phoneFramesPerS: 29,
  phoneFrameWorkP95Ms: 33.4,
  gzipBytes: WASM_GZIP_BUDGET_BYTES,
} as const;

export type Verdict = 'met' | 'missed' | 'not measured';

/** `met` when every check passes, `not measured` when a number is missing. */
function judge(values: (number | undefined)[], passes: () => boolean): Verdict {
  if (!values.every((value) => value !== undefined && Number.isFinite(value))) {
    return 'not measured';
  }
  return passes() ? 'met' : 'missed';
}

export function physicsVerdict(stepsPerSPerCar: number | undefined): Verdict {
  return judge([stepsPerSPerCar], () => stepsPerSPerCar! >= LIMITS.stepsPerSPerCar);
}

export function framesVerdict(
  framesPerS: number | undefined,
  workP95Ms: number | undefined,
): Verdict {
  return judge(
    [framesPerS, workP95Ms],
    () => framesPerS! >= LIMITS.framesPerS && workP95Ms! <= LIMITS.frameWorkP95Ms,
  );
}

export function phoneFramesVerdict(
  framesPerS: number | undefined,
  workP95Ms: number | undefined,
): Verdict {
  return judge(
    [framesPerS, workP95Ms],
    () => framesPerS! >= LIMITS.phoneFramesPerS && workP95Ms! <= LIMITS.phoneFrameWorkP95Ms,
  );
}

export function sizeVerdict(gzipBytes: number | undefined): Verdict {
  return judge([gzipBytes], () => gzipBytes! <= LIMITS.gzipBytes);
}

// The pure maths of the crowd grid view (crowd.html): where each car's cell is
// and which recorded frame a car shows at a given time.

/** One recorded drop of public/crowd/sample.json: 7 numbers per frame (position, rotation). */
export interface Drop {
  seed: number;
  outcome: 'landed' | 'crashed' | 'timed_out';
  poses: number[];
}

/** public/crowd/sample.json, written by scripts/make-crowd-sample.mjs. */
export interface CrowdSample {
  frames_per_second: number;
  /** The four wheels' poses in the body frame, 7 numbers each. */
  wheel_mounts: number[][];
  drops: Drop[];
}

export const FLOATS_PER_POSE = 7;
/** How long a finished car stays on screen before its drop starts again, in s. */
export const HOLD_S = 2;

/** The centre of car `car`'s cell on the ground, with the whole grid centred on the origin. */
export function cellCentre(
  car: number,
  count: number,
  columns: number,
  spacingM: number,
): [x: number, z: number] {
  const rows = Math.ceil(count / columns);
  const x = ((car % columns) - (columns - 1) / 2) * spacingM;
  const z = (Math.floor(car / columns) - (rows - 1) / 2) * spacingM;
  return [x, z];
}

/** Where car `car` is in its drop at `timeS`: the frame, how far towards the next one
 * (0..1), and whether the drop is over. Cars start at different points of their loop (the
 * golden ratio spreads them evenly), so the crowd does not move in step. */
export function frameAt(
  car: number,
  frameCount: number,
  framesPerSecond: number,
  timeS: number,
): { frame: number; blend: number; ended: boolean } {
  const lengthS = (frameCount - 1) / framesPerSecond;
  const loopS = lengthS + HOLD_S;
  const phaseS = ((car * 0.618034) % 1) * loopS;
  const localS = (timeS + phaseS) % loopS;
  if (localS >= lengthS) {
    return { frame: frameCount - 1, blend: 0, ended: true };
  }
  const exact = localS * framesPerSecond;
  const frame = Math.floor(exact);
  return { frame, blend: exact - frame, ended: false };
}

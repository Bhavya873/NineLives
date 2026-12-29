// The progress file the crowd page's side panel reads (docs/TRAINING.md, "Progress file"):
// its text to checked fields. Each field is checked on its own, so one bad field does not
// hide the others. Pure: no DOM, no fetch.

const FORMAT = 'ninelives-progress';
const VERSION = 1;

/** One point of the score curve. */
export interface ScorePoint {
  iteration: number;
  /** 0..1 */
  successRate: number;
}

/** The kept trial that scored highest. */
export interface BestTrial {
  change: string;
  /** 0..1 */
  successRate: number;
}

/** What a readable progress file says. null: the field is missing or invalid. */
export interface Progress {
  sample: boolean;
  iteration: number | null;
  stepsPerSecond: number | null;
  /** Good points only, in rising iteration order (empty: none recorded). */
  scores: ScorePoint[] | null;
  /** Points left out of `scores` for being invalid or out of order. */
  skippedScores: number;
  /** 'none': the file says no trial has been kept yet. */
  bestTrial: BestTrial | 'none' | null;
}

/** Either the file's fields or why none of it can be shown. */
export type ProgressFile = { progress: Progress } | { problem: string };

type Fields = Record<string, unknown>;

function isObject(value: unknown): value is Fields {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isCount(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) >= 0;
}

function isRate(value: unknown): value is number {
  return typeof value === 'number' && value >= 0 && value <= 1;
}

function parseScores(value: unknown): Pick<Progress, 'scores' | 'skippedScores'> {
  if (!Array.isArray(value)) {
    return { scores: null, skippedScores: 0 };
  }
  const scores: ScorePoint[] = [];
  for (const point of value) {
    if (!isObject(point)) {
      continue;
    }
    const { iteration, success_rate: successRate } = point;
    const last = scores.at(-1);
    if (isCount(iteration) && isRate(successRate) && (!last || iteration > last.iteration)) {
      scores.push({ iteration, successRate });
    }
  }
  return { scores, skippedScores: value.length - scores.length };
}

function parseBestTrial(value: unknown): Progress['bestTrial'] {
  if (value === null) {
    return 'none';
  }
  if (!isObject(value)) {
    return null;
  }
  const { change, success_rate: successRate } = value;
  if (typeof change !== 'string' || change.trim() === '' || !isRate(successRate)) {
    return null;
  }
  return { change: change.trim(), successRate };
}

/** Checks the text of a progress file. */
export function parseProgress(text: string): ProgressFile {
  let file: unknown;
  try {
    file = JSON.parse(text);
  } catch (error) {
    if (!(error instanceof SyntaxError)) {
      throw error;
    }
    return { problem: 'It is not complete JSON.' };
  }
  if (!isObject(file) || file['format'] !== FORMAT) {
    return { problem: `It is not a "${FORMAT}" file.` };
  }
  if (file['version'] !== VERSION) {
    return { problem: `Its version is not ${VERSION}.` };
  }
  // Without this label, sample figures could pass as a real run.
  if (typeof file['sample'] !== 'boolean') {
    return { problem: 'It does not say whether it is sample data.' };
  }
  const { iteration, steps_per_second: speed } = file;
  return {
    progress: {
      sample: file['sample'],
      iteration: isCount(iteration) ? iteration : null,
      stepsPerSecond: typeof speed === 'number' && speed > 0 && speed < Infinity ? speed : null,
      ...parseScores(file['scores']),
      bestTrial: parseBestTrial(file['best_trial']),
    },
  };
}

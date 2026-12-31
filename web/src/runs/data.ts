// The files `python -m ninelives.build_run_triage` writes (docs/recording.md), read and checked.

export const FORMAT = 'ninelives.run_triage.v1';

export interface EvalEntry {
  id: string;
  label: string;
  controller: string;
}

export interface DataIndex {
  stage: string;
  mode: string;
  first_seed: number;
  episodes: number;
  mujoco_version: string;
  car: string;
  recorded_seeds: number[];
  evals: EvalEntry[];
}

/** One episode of an eval report, as `ninelives.eval` writes it. */
export interface Row {
  seed: number;
  success: boolean;
  crash_cause: string | null;
  preset: string | null;
  strength: number | null;
  duration_s: number;
  peak_tilt_deg: number;
  air_used_kg: number;
  touchdown_fall_m_s: number | null;
}

export interface Obstacle {
  name: string;
  shape: 'plane' | 'box' | 'hull';
  position_m: number[];
  orientation_xyzw: number[];
  half_size_m: number[];
  /** Hull only: its corners in its own frame, three values each. */
  points_m?: number[];
}

export interface RecordedEvent {
  step: number;
  /** A rules event: its name, or its name keying its details. */
  event: string | Record<string, Record<string, unknown>>;
}

/** Values per step of each array of a run. Index i is step i + 1, its end. */
export const WIDTHS = {
  position_m: 3,
  rotation_xyzw: 4,
  velocity_m_s: 3,
  angular_velocity_rad_s: 3,
  thrust_n: 10,
  air_kg: 1,
  spin_rad_s: 4,
  steering_rad: 1,
  ai_in_control: 1,
} as const;
/** The same for the values the recording only holds up to the step before the last. */
export const START_WIDTHS = {
  suspension_m: 4,
  wheel_contact: 4,
  accelerometer_m_s2: 3,
} as const;
/** Values per ground contact: its position, then the force on the car. */
export const CONTACT_WIDTH = 6;

export type Run = { seed: number; steps: number } & {
  [name in keyof typeof WIDTHS | keyof typeof START_WIDTHS]: number[];
} & { contacts: number[][]; events: RecordedEvent[]; obstacles: Obstacle[] };

type Fields = Record<string, unknown>;

function fields(value: unknown, what: string): Fields {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new Error(`${what} is not an object`);
  }
  return value as Fields;
}

function list(value: unknown, what: string): unknown[] {
  if (!Array.isArray(value)) throw new Error(`${what} is not a list`);
  return value;
}

function text(value: unknown, what: string): string {
  if (typeof value !== 'string') throw new Error(`${what} is not text`);
  return value;
}

function count(value: unknown, what: string): number {
  if (!Number.isInteger(value) || (value as number) < 0) {
    throw new Error(`${what} is not a whole number`);
  }
  return value as number;
}

function numbers(value: unknown, length: number, what: string): number[] {
  const values = list(value, what);
  if (values.length !== length || !values.every(Number.isFinite)) {
    throw new Error(`${what} does not hold ${length} numbers`);
  }
  return values as number[];
}

function requireFormat(value: Fields, what: string): void {
  if (value.format !== FORMAT) {
    throw new Error(`${what} has format ${String(value.format)}; this page reads ${FORMAT}`);
  }
}

export function parseIndex(value: unknown): DataIndex {
  const index = fields(value, 'The index');
  requireFormat(index, 'The index');
  const evals = list(index.evals, 'evals').map((entry) => {
    const item = fields(entry, 'An eval');
    return {
      id: text(item.id, 'id'),
      label: text(item.label, 'label'),
      controller: text(item.controller, 'controller'),
    };
  });
  if (evals.length < 2) throw new Error('The index holds fewer than two evals');
  return {
    stage: text(index.stage, 'stage'),
    mode: text(index.mode, 'mode'),
    first_seed: count(index.first_seed, 'first_seed'),
    episodes: count(index.episodes, 'episodes'),
    mujoco_version: text(index.mujoco_version, 'mujoco_version'),
    car: text(index.car, 'car'),
    recorded_seeds: list(index.recorded_seeds, 'recorded_seeds').map((s) => count(s, 'a seed')),
    evals,
  };
}

/** The episodes of an eval report. */
export function parseReport(value: unknown): Row[] {
  const rows = list(fields(value, 'The report').episodes, 'episodes');
  return rows.map((entry) => {
    const row = fields(entry, 'An episode');
    const what = `The episode of seed ${count(row.seed, 'seed')}`;
    if (typeof row.success !== 'boolean') throw new Error(`${what}: success is not true or false`);
    for (const name of ['duration_s', 'peak_tilt_deg', 'air_used_kg']) {
      if (!Number.isFinite(row[name])) throw new Error(`${what}: ${name} is not a number`);
    }
    for (const name of ['strength', 'touchdown_fall_m_s']) {
      if (row[name] !== null) numbers([row[name]], 1, `${what}: ${name}`);
    }
    for (const name of ['crash_cause', 'preset']) {
      if (row[name] !== null) text(row[name], `${what}: ${name}`);
    }
    return row as unknown as Row;
  });
}

export function parseRun(value: unknown): Run {
  const run = fields(value, 'The recording');
  requireFormat(run, 'The recording');
  const steps = count(run.steps, 'steps');
  if (steps < 1) throw new Error('The recording has no steps');
  for (const [name, width] of Object.entries(WIDTHS)) numbers(run[name], steps * width, name);
  for (const [name, width] of Object.entries(START_WIDTHS)) {
    numbers(run[name], (steps - 1) * width, name);
  }
  const contacts = list(run.contacts, 'contacts');
  if (contacts.length !== steps - 1) throw new Error('contacts do not match the steps');
  for (const step of contacts) {
    const values = list(step, 'contacts');
    numbers(values, values.length - (values.length % CONTACT_WIDTH), 'contacts');
  }
  count(run.seed, 'seed');
  for (const entry of list(run.events, 'events')) {
    const event = fields(entry, 'An event');
    count(event.step, "An event's step");
    if (typeof event.event !== 'string') fields(event.event, 'An event');
  }
  for (const entry of list(run.obstacles, 'obstacles')) {
    const obstacle = fields(entry, 'An obstacle');
    if (!['plane', 'box', 'hull'].includes(obstacle.shape as string)) {
      throw new Error(`An obstacle has the unknown shape ${String(obstacle.shape)}`);
    }
    if (obstacle.shape === 'hull') checkCorners(obstacle.points_m);
    numbers(obstacle.position_m, 3, "An obstacle's position");
    numbers(obstacle.orientation_xyzw, 4, "An obstacle's orientation");
    numbers(obstacle.half_size_m, 3, "An obstacle's size");
  }
  return run as unknown as Run;
}

/** A hull is a solid, so it has at least four corners, each of three numbers. */
function checkCorners(value: unknown): void {
  const values = list(value, "A hull's corners");
  if (values.length < 12 || values.length % 3 !== 0) {
    throw new Error("A hull's corners are not four or more points");
  }
  numbers(values, values.length, "A hull's corners");
}

/** GETs a data file; the error names the file and what went wrong. */
export async function fetchFile(url: string, signal?: AbortSignal): Promise<Response> {
  const answer = await fetch(url, { signal });
  if (!answer.ok) throw new Error(`${url} could not be loaded (${answer.status})`);
  return answer;
}

export async function fetchJson<T>(
  url: string,
  parse: (value: unknown) => T,
  signal?: AbortSignal,
): Promise<T> {
  const answer = await fetchFile(url, signal);
  try {
    return parse(await answer.json());
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error(`${url}: ${(error as Error).message}`, { cause: error });
  }
}

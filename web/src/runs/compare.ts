// Two evals of the same seeds side by side: results, filters, sorting and pass rates.
import type { Row } from './data.ts';

export interface Pair {
  seed: number;
  base: Row;
  other: Row;
}

export type Show = 'changed' | 'broken' | 'fixed' | 'failing' | 'all';

export interface Filter {
  show: Show;
  /** A start type's text, or '' for any. */
  start: string;
  /** A result's text in the compared eval, or '' for any. */
  result: string;
  seed: string;
}

export interface Tally {
  n: number;
  baseLanded: number;
  otherLanded: number;
}

export interface Totals extends Tally {
  fixed: number;
  broken: number;
}

const words = (name: string): string => {
  const spaced = name.replaceAll('_', ' ');
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
};

/** A report holds no status for a run that neither succeeded nor crashed, so none is guessed. */
export function resultText(row: Row): string {
  if (row.success) return 'Landed';
  return row.crash_cause === null ? 'Did not land, no crash' : words(row.crash_cause);
}

/** How the run started; a report's `preset` is null for a plain drop. */
export function startText(row: Row): string {
  return row.preset === null ? 'Plain drop' : words(row.preset);
}

export function pairRows(base: Row[], other: Row[]): Pair[] {
  const bySeed = new Map(other.map((row) => [row.seed, row]));
  if (bySeed.size !== base.length || base.length !== other.length) {
    throw new Error('The two evals did not fly the same seeds');
  }
  return base.map((row) => {
    const match = bySeed.get(row.seed);
    if (!match) throw new Error(`The two evals did not fly the same seeds: ${row.seed}`);
    return { seed: row.seed, base: row, other: match };
  });
}

/** What the data command counts as a change (`success` or `crash_cause`). */
function changed({ base, other }: Pair): boolean {
  return base.success !== other.success || base.crash_cause !== other.crash_cause;
}

const SHOWN: Record<Show, (pair: Pair) => boolean> = {
  changed,
  broken: ({ base, other }) => base.success && !other.success,
  fixed: ({ base, other }) => !base.success && other.success,
  failing: ({ other }) => !other.success,
  all: () => true,
};

export function filterPairs(pairs: Pair[], filter: Filter): Pair[] {
  const seed = filter.seed.trim();
  return pairs.filter(
    (pair) =>
      SHOWN[filter.show](pair) &&
      (filter.start === '' || startText(pair.other) === filter.start) &&
      (filter.result === '' || resultText(pair.other) === filter.result) &&
      String(pair.seed).includes(seed),
  );
}

export interface Column {
  name: 'seed' | 'start' | 'strength' | 'base' | 'other' | 'sink' | 'time';
  value: (pair: Pair) => number | string | null;
}

export const COLUMNS: readonly Column[] = [
  { name: 'seed', value: (pair) => pair.seed },
  { name: 'start', value: (pair) => startText(pair.other) },
  { name: 'strength', value: (pair) => pair.other.strength },
  { name: 'base', value: (pair) => resultText(pair.base) },
  { name: 'other', value: (pair) => resultText(pair.other) },
  { name: 'sink', value: (pair) => pair.other.touchdown_fall_m_s },
  { name: 'time', value: (pair) => pair.other.duration_s },
];

/** A sorted copy. Missing values go last either way, and ties go by seed. */
export function sortPairs(pairs: Pair[], column: Column, direction: 1 | -1): Pair[] {
  return [...pairs].sort((a, b) => {
    const x = column.value(a);
    const y = column.value(b);
    if (x === y) return a.seed - b.seed;
    if (x === null) return 1;
    if (y === null) return -1;
    return (x < y ? -1 : 1) * direction;
  });
}

function tally(pairs: Pair[]): Tally {
  return {
    n: pairs.length,
    baseLanded: pairs.filter((pair) => pair.base.success).length,
    otherLanded: pairs.filter((pair) => pair.other.success).length,
  };
}

export function totals(pairs: Pair[]): Totals {
  return {
    ...tally(pairs),
    fixed: pairs.filter(SHOWN.fixed).length,
    broken: pairs.filter(SHOWN.broken).length,
  };
}

export function byStart(pairs: Pair[]): (Tally & { start: string })[] {
  const starts = [...new Set(pairs.map((pair) => startText(pair.other)))].sort();
  return starts.map((start) => ({
    start,
    ...tally(pairs.filter((pair) => startText(pair.other) === start)),
  }));
}

export function percent(part: number, whole: number): string {
  return whole === 0 ? 'none' : `${((part / whole) * 100).toFixed(1)}%`;
}

// The run list: pass rates by start type, and the sortable table of runs.
import {
  byStart,
  COLUMNS,
  percent,
  totals,
  type Column,
  type Pair,
  type Tally,
} from './compare.ts';
import { element } from './dom.ts';

export interface Sort {
  column: Column;
  direction: 1 | -1;
}

export interface Labels {
  base: string;
  other: string;
}

const HEADINGS: Record<Column['name'], string> = {
  seed: 'Seed',
  start: 'Start',
  strength: 'Kick',
  base: '',
  other: '',
  sink: 'Sink',
  time: 'Time',
};
const NUMERIC = new Set<Column['name']>(['strength', 'sink', 'time']);
/** Columns a narrow screen leaves out. */
const WIDE_ONLY = new Set<Column['name']>(['strength', 'sink', 'time']);

const classes = (name: Column['name']): string =>
  [NUMERIC.has(name) ? 'n' : '', WIDE_ONLY.has(name) ? 'wide' : ''].join(' ').trim();

export function drawHead(
  row: HTMLElement,
  labels: Labels,
  sort: Sort,
  choose: (column: Column) => void,
): void {
  row.replaceChildren(
    ...COLUMNS.map((column) => {
      const head = element('th', '', classes(column.name));
      const sorted = sort.column === column;
      const name =
        column.name === 'base' || column.name === 'other'
          ? labels[column.name]
          : HEADINGS[column.name];
      const arrow = sort.direction > 0 ? ' ↑' : ' ↓';
      const button = element('button', sorted ? name + arrow : name);
      button.type = 'button';
      button.addEventListener('click', () => choose(column));
      head.ariaSort = sorted ? (sort.direction > 0 ? 'ascending' : 'descending') : 'none';
      head.append(button);
      return head;
    }),
  );
}

function cellText(column: Column, pair: Pair): string {
  const value = column.value(pair);
  if (value === null) return 'none';
  if (column.name === 'strength') return `${(value as number).toFixed(2)}×`;
  if (column.name === 'sink') return `${(value as number).toFixed(1)} m/s`;
  if (column.name === 'time') return `${(value as number).toFixed(2)} s`;
  return String(value);
}

/** One row per run; its seed is a link to it. */
export function drawRows(
  body: HTMLElement,
  pairs: Pair[],
  link: (seed: number) => string,
  picked: number | null,
): void {
  body.replaceChildren(
    ...pairs.map((pair) => {
      const row = element('tr');
      row.dataset.seed = String(pair.seed);
      row.ariaSelected = String(pair.seed === picked);
      for (const column of COLUMNS) {
        const cell = element('td', '', classes(column.name));
        const text = cellText(column, pair);
        if (column.name === 'seed') {
          const anchor = element('a', text);
          anchor.href = link(pair.seed);
          cell.append(anchor);
        } else {
          cell.textContent = text;
        }
        if (column.name === 'base' || column.name === 'other') {
          cell.classList.add(pair[column.name].success ? 'good' : 'bad');
        }
        row.append(cell);
      }
      return row;
    }),
  );
}

export function markPicked(body: HTMLElement, seed: number): void {
  for (const row of body.querySelectorAll('tr')) {
    const picked = row.dataset.seed === String(seed);
    row.ariaSelected = String(picked);
    if (picked) row.scrollIntoView({ block: 'nearest' });
  }
}

/** Landed of n for each start type and overall. */
export function drawStarts(table: HTMLElement, pairs: Pair[], labels: Labels): void {
  const head = element('tr');
  head.append(
    element('th', 'Landed by start'),
    element('th', 'n', 'n'),
    element('th', labels.base, 'n'),
    element('th', labels.other, 'n'),
  );
  const line = (name: string, tally: Tally): HTMLTableRowElement => {
    const row = element('tr');
    row.dataset.start = name;
    row.append(
      element('th', name),
      element('td', String(tally.n), 'n'),
      element('td', `${tally.baseLanded} (${percent(tally.baseLanded, tally.n)})`, 'n'),
      element('td', `${tally.otherLanded} (${percent(tally.otherLanded, tally.n)})`, 'n'),
    );
    return row;
  };
  table.replaceChildren(
    head,
    ...byStart(pairs).map((tally) => line(tally.start, tally)),
    line('All', totals(pairs)),
  );
}

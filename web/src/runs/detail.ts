// What the page says about the selected run: its results, its events and the 3D view's key.
import { requireElement } from '../shared/dom.ts';
import { resultText, startText, type Pair } from './compare.ts';
import type { Row } from './data.ts';
import { element } from './dom.ts';
import { momentAt, type Moment } from './events.ts';

const number = (value: number | null, unit: string, digits: number): string =>
  value === null ? 'none' : `${value.toFixed(digits)}${unit}`;

function item(label: string, value: string): HTMLElement {
  const made = element('span');
  made.append(element('span', `${label} `, 'dim'), value);
  return made;
}

export function drawInfo(pair: Pair): void {
  const { base, other } = pair;
  const both = (value: (row: Row) => string) => `${value(base)} → ${value(other)}`;
  requireElement('info').replaceChildren(
    element('b', `Seed ${pair.seed}`),
    item('Start', startText(other)),
    item('Kick', number(other.strength, '×', 2)),
    item('Result', both(resultText)),
    item(
      'Peak tilt',
      both((row) => number(row.peak_tilt_deg, '°', 0)),
    ),
    item(
      'Air used',
      both((row) => number(row.air_used_kg, ' kg', 0)),
    ),
    item(
      'Sink at landing',
      both((row) => number(row.touchdown_fall_m_s, ' m/s', 1)),
    ),
  );
}

/** One button per moment, which seeks to it. */
export function drawMoments(moments: Moment[], seek: (step: number) => void): void {
  requireElement('moments').replaceChildren(
    ...moments.map((moment) => {
      const button = element('button', moment.name);
      button.type = 'button';
      button.dataset.step = String(moment.step);
      button.addEventListener('click', () => seek(moment.step));
      return button;
    }),
  );
}

/** Marks the last moment at or before `step`. */
export function markMoment(moments: Moment[], step: number): void {
  const current = momentAt(moments, step);
  for (const [i, button] of [...requireElement('moments').children].entries()) {
    button.ariaCurrent = String(i === current);
  }
}

// The words and numbers beside the views (SPEC §11.6): the tested results of the chosen
// stage (headline, chart, the autopilot comparison) and the live table of this round.
// DOM only.
import { requireElement, setText } from '../shared/dom.ts';
import { ARENAS, arenaName } from './arena-choice.ts';
import type { RunEntry } from './checkpoints.ts';
import { type CurveFile, curveSeries, curveSvg } from './curve.ts';
import {
  AUTOPILOT,
  AUTOPILOT_DROPS,
  AUTOPILOT_SOURCE,
  OBSTACLE_DROPS,
  OBSTACLE_SOURCE,
  changeText,
  percentText,
} from './results.ts';
import { type StageTab, arenaTab } from './showcase.ts';
import type { StagePanel } from './stage-panel.ts';

export const NO_RESULTS_TEXT = 'No test results found.';

/** A checkpoint's training steps in millions, e.g. "16M". */
export function stepsText(steps: number): string {
  return `${Number((steps / 1e6).toFixed(1))}M`;
}

function element<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  text = '',
  className = '',
): HTMLElementTagNameMap[K] {
  const made = document.createElement(tag);
  made.textContent = text;
  made.className = className;
  return made;
}

/** A note and where its numbers come from: "Source" opens the file's path. */
function footnote(note: string, path: string): HTMLElement {
  const details = element('details', '', 'source note');
  const summary = element('summary', 'Source');
  summary.title = path;
  details.append(summary, element('code', path));
  const line = element('div', '', 'footnote');
  line.append(element('span', note, 'note'), details);
  return line;
}

/** Shows the tested results of `kind`'s stage. */
export function showResults(curve: CurveFile | null, kind: (typeof ARENAS)[number]): void {
  const section = requireElement('results');
  const tab: StageTab = arenaTab(kind);
  const points = curve ? curveSeries(curve, tab) : [];
  const first = points[0];
  const last = points.at(-1);
  const title = element('h2', `${arenaName(kind)}: test landings`);
  if (!curve || !first || !last) {
    section.replaceChildren(title, element('p', NO_RESULTS_TEXT));
    return;
  }
  const headline = element('p', '', 'headline');
  for (const [point, when] of [
    [first, 'after'],
    [last, 'after'],
  ] as const) {
    const figure = element('span', '', 'figure');
    figure.append(
      element('strong', percentText(point.rate)),
      element('span', `${when} ${stepsText(point.steps)} steps`),
    );
    headline.appendChild(figure);
  }
  const chart = element('div', '', 'chart');
  chart.innerHTML = curveSvg(curve, tab);
  const obstacles = tab === 'arena';
  const drops = obstacles ? OBSTACLE_DROPS : curve.episodes;
  const source = obstacles ? OBSTACLE_SOURCE : `checkpoints/${curve.run_id}/curve.json`;
  section.replaceChildren(
    title,
    headline,
    element('p', changeText(first.rate, last.rate), 'change'),
    chart,
    footnote(`Full scale. ${drops} drops each.`, source),
    ...comparison(tab),
  );
}

/** The plain autopilot against the autopilot with the AI, where a file has both. */
function comparison(tab: StageTab): HTMLElement[] {
  const rates = AUTOPILOT[tab];
  if (!rates) {
    return [];
  }
  const list = element('dl', '', 'versus');
  for (const [name, rate] of [
    ['Autopilot alone', rates.alone],
    ['Autopilot with the AI', rates.withAi],
  ] as const) {
    list.append(element('dt', name), element('dd', percentText(rate)));
  }
  return [
    element('h3', 'What the AI adds'),
    list,
    footnote(`Final model. ${AUTOPILOT_DROPS} other drops.`, AUTOPILOT_SOURCE),
  ];
}

/** The live table: one row per stage, one column per checkpoint, cars landed this round. */
export interface Board {
  /** `cells[stage][checkpoint]` */
  cells: HTMLTableCellElement[][];
}

export function createBoard(run: RunEntry, carsPerCheckpoint: number): Board {
  const table = requireElement('viewer-board');
  const caption = element('caption', `Landed this round, of ${carsPerCheckpoint}`);
  const head = element('tr');
  head.appendChild(element('th', 'Steps'));
  for (const entry of run.checkpoints) {
    const cell = element('th', stepsText(entry.steps));
    cell.scope = 'col';
    head.appendChild(cell);
  }
  table.replaceChildren(caption, head);
  const cells = ARENAS.map((kind) => {
    const row = element('tr');
    const name = element('th', arenaName(kind));
    name.scope = 'row';
    row.appendChild(name);
    const made = run.checkpoints.map(() => row.appendChild(element('td', '–')));
    table.appendChild(row);
    return made;
  });
  return { cells };
}

export function updateBoard(board: Board, panels: StagePanel[]): void {
  board.cells.forEach((row, stage) => {
    const panel = panels[stage];
    row.forEach((cell, checkpoint) => {
      if (panel && panel.rows.length > checkpoint) {
        const landed = panel.landed[checkpoint] ?? 0;
        // A dash until one of the row's cars has finished: 0 would read as all failed.
        setText(cell, landed + (panel.crashed[checkpoint] ?? 0) > 0 ? String(landed) : '–');
        const crashed = `${panel.crashed[checkpoint] ?? 0} crashed`;
        if (cell.title !== crashed) {
          cell.title = crashed;
        }
      }
    });
  });
}

// The crowd page's side panel (SPEC §11.6): reads crowd/progress.json once and shows its
// iteration, steps per second, score curve and best trial. Every figure comes from the file.
// File text is written with textContent only; the chart's markup is built from checked numbers.
import { requireElement, setText } from '../shared/dom.ts';
import { CHART_PAD, type Tick, chartSvg, rateGrid, rateLine, ratePlot, xAxis } from './chart.ts';
import { type Progress, type ProgressFile, type ScorePoint, parseProgress } from './progress.ts';

const TIMEOUT_MS = 10_000;
/** With more points than this, only the latest gets a dot, so the line stays readable. */
const MAX_DOTS = 40;
const ABSENT = 'Not recorded';
const UNREADABLE = 'The progress file could not be read.';
const MISSING = 'No progress file found.';

function percent(rate: number): string {
  return `${Math.round(rate * 1000) / 10}%`;
}

function grouped(value: number): string {
  return value.toLocaleString('en-US', { maximumFractionDigits: 0 });
}

function iterationTicks(last: number): Tick[] {
  const unit = last === 1 ? 'iteration' : 'iterations';
  if (last === 0) {
    return [{ value: 0, anchor: 'start', text: '0 iterations' }];
  }
  const ticks: Tick[] = [{ value: 0, anchor: 'middle', text: '0' }];
  const middle = Math.round(last / 2);
  if (middle < last) {
    ticks.push({ value: middle, anchor: 'middle', text: grouped(middle) });
  }
  ticks.push({ value: last, anchor: 'end', text: `${grouped(last)} ${unit}` });
  return ticks;
}

/** An SVG (as text), `width` wide, of the mean success rate against iterations. `points` are
 * in rising iteration order and there is at least one. */
export function progressSvg(points: ScorePoint[], width: number): string {
  const last = points[points.length - 1] as ScorePoint;
  const first = points[0] as ScorePoint;
  const plot = ratePlot(width, Math.max(1, last.iteration));
  const line = rateLine(
    plot,
    points.map((point) => [point.iteration, point.successRate]),
  );
  const dots = (points.length > MAX_DOTS ? [last] : points)
    .map(
      (point) =>
        `<circle cx="${plot.x(point.iteration).toFixed(1)}" cy="${plot.y(point.successRate).toFixed(1)}" r="3.5" class="chart-dot"/>`,
    )
    .join('');
  const at = (point: ScorePoint) =>
    `${percent(point.successRate)} at iteration ${grouped(point.iteration)}`;
  const summary = points.length === 1 ? at(last) : `From ${at(first)} to ${at(last)}`;
  return chartSvg(
    plot,
    summary,
    `${rateGrid(plot)}${line}${dots}${xAxis(plot, iterationTicks(last.iteration))}`,
  );
}

/** Writes `text` into element `id`, styled as absent when there is no value. */
function showValue(id: string, text: string | null, absent = ABSENT): void {
  const element = requireElement(id);
  setText(element, text ?? absent);
  element.classList.toggle('is-absent', text === null);
}

function showChart(scores: ScorePoint[] | null): void {
  const chart = requireElement('progress-chart');
  if (!scores || scores.length === 0) {
    showValue('progress-chart', null, scores ? 'No scores yet' : ABSENT);
    return;
  }
  // Drawn at the box's own width, so the labels keep their type size on every screen.
  new ResizeObserver(() => {
    const width = Math.floor(chart.clientWidth);
    if (width > CHART_PAD.left + CHART_PAD.right) {
      chart.innerHTML = progressSvg(scores, width);
    }
  }).observe(chart);
}

function showProgress(progress: Progress): void {
  const { iteration, stepsPerSecond, scores, skippedScores, bestTrial } = progress;
  requireElement('progress-message').hidden = true;
  requireElement('progress-body').hidden = false;
  requireElement('progress-sample').hidden = !progress.sample;
  showValue('progress-iteration', iteration === null ? null : grouped(iteration));
  showValue('progress-speed', stepsPerSecond === null ? null : grouped(stepsPerSecond));
  showChart(scores);
  const skipped = requireElement('progress-skipped');
  skipped.hidden = skippedScores === 0;
  setText(
    skipped,
    `${grouped(skippedScores)} invalid score ${skippedScores === 1 ? 'point' : 'points'} skipped`,
  );
  const trial = bestTrial === 'none' ? null : bestTrial;
  showValue(
    'progress-best-rate',
    trial && percent(trial.successRate),
    bestTrial === 'none' ? 'No trial kept yet' : ABSENT,
  );
  requireElement('progress-best-unit').hidden = !trial;
  setText(requireElement('progress-best-change'), trial?.change ?? '');
}

/** Fetches and checks the file. A problem is the whole sentence the panel shows. */
async function readProgress(url: string): Promise<ProgressFile> {
  const response = await fetch(url, {
    cache: 'no-cache',
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  // Vite's dev and preview servers answer a missing file with the game page, not a 404.
  const isPage = response.headers.get('content-type')?.includes('text/html') ?? false;
  if (response.status === 404 || (response.ok && isPage)) {
    return { problem: MISSING };
  }
  if (!response.ok) {
    return { problem: `${UNREADABLE} The server answered ${response.status}.` };
  }
  const file = parseProgress(await response.text());
  return 'problem' in file ? { problem: `${UNREADABLE} ${file.problem}` } : file;
}

/** Fills the panel from the progress file at `url`, or says why it cannot. */
export async function startProgressPanel(url: string): Promise<void> {
  let file: ProgressFile;
  try {
    file = await readProgress(url);
  } catch (error) {
    console.error(error);
    file = { problem: `${UNREADABLE} It could not be fetched.` };
  }
  if ('problem' in file) {
    setText(requireElement('progress-message'), file.problem);
    return;
  }
  showProgress(file.progress);
}

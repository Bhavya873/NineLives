// The training viewer's curve (plan G5): how each committed checkpoint flies in the CURRENT
// physics, per stage. `python -m ninelives.export --viewer-curve` writes `curve.json`; this
// module types it and draws one stage's line as an SVG string. Pure: no DOM, no wasm. The
// marks carry classes; viewer.css colours them with the theme tokens.
import { OBSTACLE_DROPS, beyondChance } from './results.ts';

/** The title the plan requires: it is a re-evaluation, not the training history. */
export const CURVE_TITLE = 'Checkpoint evaluation under current physics';

/** One stage's rates for one checkpoint, each 0..1. */
interface StageRates {
  success_rate: number;
  save_rate?: number;
  crash_rate?: number;
}

/** One checkpoint's row of the curve file. */
interface CurveCheckpoint {
  file: string;
  steps: number;
  policy_hash: string | null;
  stages: Record<string, StageRates>;
}

/** The contents of `checkpoints/<run>/curve.json`. */
export interface CurveFile {
  title: string;
  run_id: string;
  episodes: number;
  stages: string[];
  physics_hash: string;
  controller_config_hash: string;
  git_sha: string;
  checkpoints: CurveCheckpoint[];
}

/** One plotted point. */
interface CurvePoint {
  steps: number;
  rate: number;
  file: string;
}

/** `stage`'s success rate per checkpoint, in training order (empty for an unknown stage). */
export function curveSeries(curve: CurveFile, stage: string): CurvePoint[] {
  const points: CurvePoint[] = [];
  for (const entry of curve.checkpoints) {
    const rates = entry.stages[stage];
    if (rates) {
      points.push({ steps: entry.steps, rate: rates.success_rate, file: entry.file });
    }
  }
  return points;
}

/** The checkpoint with the highest success rate on `stage` (the later one on a tie), or
 * null when the stage has no points. */
export function bestCheckpoint(curve: CurveFile, stage: string): CurvePoint | null {
  let best: CurvePoint | null = null;
  for (const point of curveSeries(curve, stage)) {
    if (best === null || point.rate >= best.rate) {
      best = point;
    }
  }
  return best;
}

/** Throws unless `value` looks like a curve file, so a bad file fails loudly. */
export function parseCurve(value: unknown): CurveFile {
  const curve = value as Partial<CurveFile> | null;
  if (!curve || curve.title !== CURVE_TITLE || !Array.isArray(curve.checkpoints)) {
    throw new Error(`curve.json is not a "${CURVE_TITLE}" file`);
  }
  return curve as CurveFile;
}

const WIDTH = 328;
const HEIGHT = 112;
const PAD = { left: 40, right: 8, top: 10, bottom: 26 };

/** An SVG (as text) of `stage`'s success rate against training steps; the best point is
 * filled rust. Rates run 0..100 % up the page. */
export function curveSvg(curve: CurveFile, stage: string): string {
  const points = curveSeries(curve, stage);
  const best = bestCheckpoint(curve, stage);
  // With every checkpoint level there is no best one to point at.
  const marked = points.some((point) => point.rate !== best?.rate) ? best : null;
  const drops = stage === 'arena' ? OBSTACLE_DROPS : curve.episodes;
  const maxSteps = Math.max(1, ...points.map((point) => point.steps));
  const x = (steps: number) => PAD.left + ((WIDTH - PAD.left - PAD.right) * steps) / maxSteps;
  const y = (rate: number) => PAD.top + (HEIGHT - PAD.top - PAD.bottom) * (1 - rate);
  const grid = [0, 0.5, 1]
    .map(
      (rate) =>
        `<line x1="${PAD.left}" x2="${WIDTH - PAD.right}" y1="${y(rate)}" y2="${y(rate)}" class="chart-grid"/>` +
        `<text x="${PAD.left - 4}" y="${y(rate) + 4}" text-anchor="end" class="chart-text">${rate * 100}%</text>`,
    )
    .join('');
  const line = points.map((point) => `${x(point.steps).toFixed(1)},${y(point.rate).toFixed(1)}`);
  const dots = points
    .map((point) => {
      const kind = point.file === marked?.file ? 'chart-best' : 'chart-dot';
      return (
        `<circle cx="${x(point.steps).toFixed(1)}" cy="${y(point.rate).toFixed(1)}" r="${kind === 'chart-best' ? 5 : 3.5}" class="${kind}">` +
        `<title>${point.file}: ${(point.rate * 100).toFixed(0)}% at ${(point.steps / 1e6).toFixed(0)}M steps</title></circle>`
      );
    })
    .join('');
  const axis = points.length > 0 ? stepsAxis(x, maxSteps) : '';
  const label = marked
    ? bestLabel(
        x(marked.steps),
        y(marked.rate),
        `${bestWord(points, marked, drops)}: ${stepsTick(marked.steps)}`,
      )
    : '';
  const summary = points
    .map((point) => `${stepsTick(point.steps)}: ${Number((point.rate * 100).toFixed(1))}%`)
    .join(', ');
  return (
    `<svg viewBox="0 0 ${WIDTH} ${HEIGHT}" width="${WIDTH}" height="${HEIGHT}" role="img" aria-label="${summary}">` +
    `${grid}<polyline class="chart-line" points="${line.join(' ')}"/>${dots}${label}${axis}</svg>`
  );
}

/** "Best" only when the point is clearly above every other (beyondChance); else "Highest". */
function bestWord(points: CurvePoint[], best: CurvePoint, drops: number): string {
  const others = points.filter((point) => point.file !== best.file).map((point) => point.rate);
  return beyondChance(best.rate, Math.max(...others), drops) ? 'Best' : 'Highest';
}

/** "Best: 48M" beside the marked point: above it, or below when it is near the top. */
function bestLabel(x: number, y: number, text: string): string {
  const anchor = x > WIDTH - 40 ? 'end' : 'middle';
  const baseline = y < PAD.top + 18 ? y + 19 : y - 9;
  return `<text x="${x.toFixed(1)}" y="${baseline.toFixed(1)}" text-anchor="${anchor}" class="chart-text chart-best-label">${text}</text>`;
}

/** The x axis under the plot: ticks at 0, the middle and the end, in training steps. */
function stepsAxis(x: (steps: number) => number, maxSteps: number): string {
  const baseY = HEIGHT - PAD.bottom;
  return [
    { steps: 0, anchor: 'middle', text: '0' },
    { steps: maxSteps / 2, anchor: 'middle', text: stepsTick(maxSteps / 2) },
    { steps: maxSteps, anchor: 'end', text: `${stepsTick(maxSteps)} steps` },
  ]
    .map(
      ({ steps, anchor, text }) =>
        `<line x1="${x(steps)}" x2="${x(steps)}" y1="${baseY}" y2="${baseY + 4}" class="chart-grid chart-tick"/>` +
        `<text x="${x(steps)}" y="${baseY + 19}" text-anchor="${anchor}" class="chart-text">${text}</text>`,
    )
    .join('');
}

/** A tick's label for a step count: "0", "40k", "5M", "150M". */
export function stepsTick(steps: number): string {
  if (steps === 0) {
    return '0';
  }
  if (steps < 1e6) {
    return `${Math.round(steps / 1e3)}k`;
  }
  return `${Number((steps / 1e6).toFixed(1))}M`;
}

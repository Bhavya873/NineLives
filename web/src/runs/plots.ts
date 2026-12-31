// The plots: who had the nozzles, wheels on the ground, and the run's quantities over time.
import { STEPS_PER_S } from './clock.ts';
import type { Run } from './data.ts';
import type { Moment } from './events.ts';
import { SERIES, valuesAt, type Series } from './series.ts';
import { cssColour } from './theme.ts';

export interface PlotState {
  run: Run | null;
  ghost: Run | null;
  /** The run's controller, e.g. "pd" or "hybrid". */
  controller: string;
  moments: Moment[];
  step: number;
  end: number;
}

const LEFT = 92;
const RIGHT = 12;
const STRIP_H = 18;
const AXIS_H = 20;

const stepX = (step: number, end: number, width: number): number =>
  LEFT + (step / end) * (width - LEFT - RIGHT);

/** The step under a horizontal position on the plots. */
export function stepAt(x: number, end: number, width: number): number {
  return Math.round(((x - LEFT) / (width - LEFT - RIGHT)) * end);
}

/** The smallest round number at or above `max`. */
export function niceMax(max: number): number {
  if (!(max > 0)) return 1;
  const power = 10 ** Math.floor(Math.log10(max));
  return [1, 2, 2.5, 5, 10].map((k) => k * power).find((value) => value >= max)!;
}

interface Painter {
  context: CanvasRenderingContext2D;
  width: number;
  colour: (name: string) => string;
  state: PlotState & { run: Run };
}

function strip(painter: Painter, y: number, name: string, label: (step: number) => string): void {
  const { context, width, colour, state } = painter;
  context.textAlign = 'left';
  context.fillStyle = colour('--dim');
  context.fillText(name, 12, y + 8);
  const last = state.run.steps;
  let from = 1;
  for (let step = 2; step <= last + 1; step += 1) {
    const text = label(from);
    if (step <= last && label(step) === text) continue;
    const x0 = stepX(from - 1, state.end, width);
    const x1 = stepX(step - 1, state.end, width);
    context.fillStyle = colour(text === 'AI' || text === 'In air' ? '--sel' : '--line');
    context.fillRect(x0, y, Math.max(1, x1 - x0 - 1), STRIP_H - 3);
    if (x1 - x0 > context.measureText(text).width + 8) {
      context.fillStyle = colour('--ink');
      context.fillText(text, x0 + 4, y + 8);
    }
    from = step;
  }
}

function controlText(state: PlotState & { run: Run }, step: number): string {
  if (state.controller !== 'hybrid') return state.controller.toUpperCase();
  return state.run.ai_in_control[step - 1] ? 'AI' : 'PD';
}

function wheelText(run: Run, step: number): string {
  const contact = valuesAt(run, 'wheel_contact', step);
  if (!contact) return 'Not recorded';
  const down = contact.filter(Boolean).length;
  if (down === 0) return 'In air';
  return down === contact.length ? 'All down' : `${down} down`;
}

/** The values of a series over a run; steps with no value are left out. */
function trace(series: Series, run: Run): [number, number][] {
  const points: [number, number][] = [];
  for (let step = 1; step <= run.steps; step += 1) {
    const value = series.at(run, step);
    if (value !== null) points.push([step, value]);
  }
  return points;
}

function line(
  painter: Painter,
  points: [number, number][],
  range: [number, number],
  [y0, y1]: [number, number],
  style: string,
): void {
  const { context, width, colour, state } = painter;
  const [low, high] = range;
  context.beginPath();
  points.forEach(([step, value], i) => {
    const x = stepX(step, state.end, width);
    const y = y1 - ((value - low) / (high - low)) * (y1 - y0);
    if (i === 0) context.moveTo(x, y);
    else context.lineTo(x, y);
  });
  context.strokeStyle = colour(style);
  context.lineWidth = style === '--new' ? 1.5 : 1.25;
  context.stroke();
}

function rule(painter: Painter, from: [number, number], to: [number, number], name: string): void {
  const { context, colour } = painter;
  context.beginPath();
  context.moveTo(...from);
  context.lineTo(...to);
  context.strokeStyle = colour(name);
  context.lineWidth = 1;
  context.stroke();
}

/** The value beside a plot: what the run held at the clock's step. */
function reading(series: Series, run: Run, step: number): string {
  if (step > run.steps) return 'ended';
  const value = series.at(run, step);
  if (value === null) return 'not recorded';
  const unit = series.unit === '°' ? '°' : ` ${series.unit}`;
  return `${value.toFixed(series.digits)}${unit}`;
}

function panel(painter: Painter, series: Series, top: number, height: number): void {
  const { context, width, colour, state } = painter;
  const y0 = top + 6;
  const y1 = top + height - 4;
  const main = trace(series, state.run);
  const other = state.ghost ? trace(series, state.ghost) : [];
  const high = niceMax(Math.max(0, ...main.map(([, v]) => v), ...other.map(([, v]) => v)));
  for (const y of [y0, y1]) {
    rule(painter, [LEFT, Math.round(y) + 0.5], [width - RIGHT, Math.round(y) + 0.5], '--line');
  }
  context.fillStyle = colour('--dim');
  context.textAlign = 'right';
  context.fillText(String(high), LEFT - 6, y0 + 4);
  context.fillText('0', LEFT - 6, y1 - 4);
  line(painter, other, [0, high], [y0, y1], '--old');
  line(painter, main, [0, high], [y0, y1], '--new');
  context.textAlign = 'left';
  context.fillStyle = colour('--ink');
  context.fillText(series.name, 12, y0 + 5);
  if (height <= 44) return;
  context.fillStyle = colour('--new');
  context.fillText(reading(series, state.run, state.step), 12, y0 + 20);
  if (state.ghost && height > 56) {
    context.fillStyle = colour('--old');
    context.fillText(reading(series, state.ghost, state.step), 12, y0 + 35);
  }
}

export function drawPlots(canvas: HTMLCanvasElement, state: PlotState): void {
  const context = canvas.getContext('2d');
  if (!context) return;
  const { clientWidth: width, clientHeight: height } = canvas;
  const scale = window.devicePixelRatio;
  if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
  }
  context.setTransform(scale, 0, 0, scale, 0, 0);
  context.clearRect(0, 0, width, height);
  const { run } = state;
  if (!run) {
    delete canvas.dataset.step;
    return;
  }
  context.font = '12px Inter, system-ui, sans-serif';
  context.textBaseline = 'middle';
  const painter: Painter = { context, width, colour: cssColour, state: { ...state, run } };
  strip(painter, 2, 'Control', (step) => controlText(painter.state, step));
  strip(painter, 2 + STRIP_H, 'Wheels', (step) => wheelText(run, step));
  const top = 2 * STRIP_H + 6;
  const rowHeight = (height - top - AXIS_H) / SERIES.length;
  SERIES.forEach((series, i) => panel(painter, series, top + i * rowHeight, rowHeight));

  // About six labels, at a round spacing.
  const tick_s = niceMax(state.end / STEPS_PER_S / 6);
  context.textAlign = 'center';
  context.fillStyle = cssColour('--dim');
  for (let t = 0; t * STEPS_PER_S <= state.end; t += tick_s) {
    const label = String(Number(t.toFixed(3)));
    context.fillText(label, stepX(t * STEPS_PER_S, state.end, width), height - AXIS_H / 2);
  }
  context.setLineDash([3, 3]);
  for (const moment of state.moments) {
    const x = stepX(moment.step, state.end, width);
    rule(painter, [x, top], [x, height - AXIS_H], '--dim');
  }
  context.setLineDash([]);
  const cursor = stepX(state.step, state.end, width);
  rule(painter, [cursor, 0], [cursor, height - AXIS_H], '--ink');
  canvas.dataset.step = String(state.step);
}

// What the viewer pages' line charts share: the plot's scales, the 0..100 % rate grid, the
// line and the x axis, as SVG strings. Pure: no DOM. chart.css colours the marks.

/** The plot's height and margins, in SVG units (CSS pixels when drawn at its own width). */
export const CHART_HEIGHT = 112;
export const CHART_PAD = { left: 40, right: 8, top: 10, bottom: 26 };

/** A plot's width and the scales from data to SVG units. */
export interface Plot {
  width: number;
  x: (value: number) => number;
  /** `rate` is 0..1; 1 is the top of the plot. */
  y: (rate: number) => number;
}

/** A tick under the plot. */
export interface Tick {
  value: number;
  anchor: 'start' | 'middle' | 'end';
  text: string;
}

/** A plot `width` wide whose x axis runs from 0 to `maxX` (above 0). */
export function ratePlot(width: number, maxX: number): Plot {
  const { left, right, top, bottom } = CHART_PAD;
  return {
    width,
    x: (value) => left + ((width - left - right) * value) / maxX,
    y: (rate) => top + (CHART_HEIGHT - top - bottom) * (1 - rate),
  };
}

/** Horizontal lines at 0, 50 and 100 %, each with its percentage. */
export function rateGrid({ width, y }: Plot): string {
  return [0, 0.5, 1]
    .map(
      (rate) =>
        `<line x1="${CHART_PAD.left}" x2="${width - CHART_PAD.right}" y1="${y(rate)}" y2="${y(rate)}" class="chart-grid"/>` +
        `<text x="${CHART_PAD.left - 4}" y="${y(rate) + 4}" text-anchor="end" class="chart-text">${rate * 100}%</text>`,
    )
    .join('');
}

/** The line through `points`, each an x value and a rate. */
export function rateLine({ x, y }: Plot, points: [value: number, rate: number][]): string {
  const line = points.map(([value, rate]) => `${x(value).toFixed(1)},${y(rate).toFixed(1)}`);
  return `<polyline class="chart-line" points="${line.join(' ')}"/>`;
}

/** The x axis under the plot: a mark and a label per tick. */
export function xAxis({ x }: Plot, ticks: Tick[]): string {
  const baseY = CHART_HEIGHT - CHART_PAD.bottom;
  return ticks
    .map(
      ({ value, anchor, text }) =>
        `<line x1="${x(value)}" x2="${x(value)}" y1="${baseY}" y2="${baseY + 4}" class="chart-grid chart-tick"/>` +
        `<text x="${x(value)}" y="${baseY + 19}" text-anchor="${anchor}" class="chart-text">${text}</text>`,
    )
    .join('');
}

/** The whole chart: `marks` inside an image labelled `summary`. */
export function chartSvg({ width }: Plot, summary: string, marks: string): string {
  return `<svg viewBox="0 0 ${width} ${CHART_HEIGHT}" width="${width}" height="${CHART_HEIGHT}" role="img" aria-label="${summary}">${marks}</svg>`;
}

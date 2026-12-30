// Summarises frame timings for the measuring scripts and the MuJoCo bench page.

/** Mean and percentiles of a set of times, in ms, to two decimals. */
export interface TimeSummary {
  mean: number;
  median: number;
  p95: number;
  max: number;
}

export function summarizeTimes(times: readonly number[]): TimeSummary {
  if (times.length === 0) {
    throw new Error('No times to summarise');
  }
  const sorted = [...times].sort((a, b) => a - b);
  const at = (share: number): number =>
    sorted[Math.min(sorted.length - 1, Math.floor(share * sorted.length))] ?? 0;
  const mean = times.reduce((sum, value) => sum + value, 0) / times.length;
  const round = (value: number): number => Math.round(value * 100) / 100;
  return { mean: round(mean), median: round(at(0.5)), p95: round(at(0.95)), max: round(at(1)) };
}

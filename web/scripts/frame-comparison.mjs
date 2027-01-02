// How compare-frame-times.mjs judges runs of two builds (medians, spread and the frame limit)
// and how measure-scene-cost.mjs names the costliest part of a scene.

/** The measures of one run, and whether a higher value is the worse one. */
const MEASURES = {
  frames_per_s: { higherIsWorse: false },
  work_median_ms: { higherIsWorse: true },
  work_p95_ms: { higherIsWorse: true },
};

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function summarize(values) {
  return { median: median(values), spread: [Math.min(...values), Math.max(...values)] };
}

/** "same" unless the medians are further apart than the runs of either build are. */
function changeBetween(before, after, higherIsWorse) {
  const width = ({ spread: [low, high] }) => high - low;
  const gap = after.median - before.median;
  if (Math.abs(gap) <= Math.max(width(before), width(after))) {
    return 'same';
  }
  return gap > 0 === higherIsWorse ? 'slower' : 'faster';
}

/**
 * Compares the runs of one case before and after. `verdict` judges (frames per second,
 * work p95) against the limit. A miss that is no slower than before is marked to check
 * alone, since load on the machine may be its cause.
 */
export function compareRuns(beforeRuns, afterRuns, verdict) {
  if (beforeRuns.length === 0 || afterRuns.length === 0) {
    throw new Error('frame-comparison.mjs: no runs to compare');
  }
  const measures = Object.entries(MEASURES).map(([name, { higherIsWorse }]) => {
    const before = summarize(beforeRuns.map((run) => run[name]));
    const after = summarize(afterRuns.map((run) => run[name]));
    return [name, { before, after, change: changeBetween(before, after, higherIsWorse) }];
  });
  const compared = Object.fromEntries(measures);
  const isSlower = Object.values(compared).some(({ change }) => change === 'slower');
  const judge = (side, runs) => ({
    of_medians: verdict(compared.frames_per_s[side].median, compared.work_p95_ms[side].median),
    runs_missed: runs.filter((run) => verdict(run.frames_per_s, run.work_p95_ms) === 'missed')
      .length,
  });
  const limit = { before: judge('before', beforeRuns), after: judge('after', afterRuns) };
  const missed = limit.after.of_medians === 'missed' || limit.after.runs_missed > 0;
  return {
    ...compared,
    limit,
    ...(missed && !isSlower ? { note: 'to check alone' } : {}),
    runs: { before: beforeRuns, after: afterRuns },
  };
}

/**
 * Names the part of a scene whose leaving out saves the most frame work. Each of `rounds`
 * holds one run of every case, `nothing` (all drawn) among them, taken one after another, so
 * each saving is taken within its round and load that drifts between rounds cancels.
 */
export function costliestPart(rounds) {
  if (rounds.length === 0) {
    throw new Error('frame-comparison.mjs: no rounds to compare');
  }
  const parts = Object.keys(rounds[0]).filter((name) => name !== 'nothing');
  const savings = parts.map((part) => [
    part,
    summarize(
      rounds.map((round) => {
        const saved = round.nothing.work_median_ms - round[part].work_median_ms;
        return Math.round(saved * 100) / 100;
      }),
    ),
  ]);
  const [costliest] = savings.reduce((most, next) =>
    next[1].median > most[1].median ? next : most,
  );
  return { costliest, saved_work_ms: Object.fromEntries(savings) };
}

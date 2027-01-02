// Times the game and the crowd view of two builds in turns, so that load on the machine falls
// on both alike, and writes every run, the medians and their spread to one file in results/.
// Build each version with `npm run wasm:release` and `npm run build`, copy its dist folder
// aside, then `node scripts/compare-frame-times.mjs <before-dist> <before-commit>
// <after-dist> <after-commit> <result-name>`.
import { existsSync, writeFileSync } from 'node:fs';
import { loadavg } from 'node:os';
import { join, resolve } from 'node:path';

import { preview } from 'vite';

import { framesVerdict, LIMITS } from '../bench/limits.ts';
import {
  CROWD_SCREENS,
  framesPerSecond,
  launchChromium,
  machineOf,
  measureCrowd,
  measureGame,
} from './frame-timing.mjs';
import { compareRuns } from './frame-comparison.mjs';

const PAIRS = 5;
const SIDES = [
  { side: 'before', port: 4322 },
  { side: 'after', port: 4323 },
];
const USAGE =
  'Usage: node scripts/compare-frame-times.mjs <before-dist> <before-commit> <after-dist> <after-commit> <result-name>';

const [beforeDist, beforeCommit, afterDist, afterCommit, resultName] = process.argv.slice(2);
if (process.argv.length !== 7 || !/^[a-z0-9_]+$/.test(resultName)) {
  console.error(USAGE);
  process.exit(1);
}
const builds = [beforeDist, afterDist].map((dist) => resolve(dist));
for (const build of builds) {
  if (!existsSync(join(build, 'crowd.html'))) {
    console.error(`No built pages in ${build}\n${USAGE}`);
    process.exit(1);
  }
}

/** One run of every case against one build. */
async function runCases(browser, url) {
  const game = await measureGame(browser, url);
  const runs = { game };
  for (const screen of CROWD_SCREENS) {
    runs[`crowd_${screen.name}`] = await measureCrowd(browser, url, screen);
  }
  return Object.fromEntries(
    Object.entries(runs).map(([name, { work_ms, interval_ms }]) => [
      name,
      {
        frames_per_s: framesPerSecond(interval_ms),
        work_median_ms: work_ms.median,
        work_p95_ms: work_ms.p95,
        load_1m: Math.round(loadavg()[0] * 10) / 10,
      },
    ]),
  );
}

const servers = [];
let browser;
try {
  for (const [index, { port }] of SIDES.entries()) {
    servers.push(
      await preview({ build: { outDir: builds[index] }, preview: { port, strictPort: true } }),
    );
  }
  browser = await launchChromium();
  const runs = { before: [], after: [] };
  for (let pair = 1; pair <= PAIRS; pair += 1) {
    for (const { side, port } of SIDES) {
      console.log(`pair ${pair} of ${PAIRS}: ${side}`);
      runs[side].push(await runCases(browser, `http://localhost:${port}`));
    }
  }
  const cases = Object.keys(runs.before[0]).map((name) => [
    name,
    compareRuns(
      runs.before.map((run) => run[name]),
      runs.after.map((run) => run[name]),
      framesVerdict,
    ),
  ]);
  const result = {
    generated_by: 'web/scripts/compare-frame-times.mjs',
    note: 'Headed Chromium on this computer, before and after taking turns. game: the playground with ArrowUp held; crowd_phone is a phone-sized window, not a phone. spread: the lowest and highest run. change: "same" when the medians differ by no more than the wider spread.',
    date: new Date().toISOString().slice(0, 10),
    commits: { before: beforeCommit, after: afterCommit },
    machine: machineOf(browser),
    pairs: PAIRS,
    limit: { frames_per_s: LIMITS.framesPerS, work_p95_ms: LIMITS.frameWorkP95Ms },
    cases: Object.fromEntries(cases),
  };
  writeFileSync(
    new URL(`../../results/${resultName}.json`, import.meta.url),
    `${JSON.stringify(result, null, 2)}\n`,
  );
  console.log(JSON.stringify(result.cases, null, 2));
} finally {
  await browser?.close();
  await Promise.all(servers.map((server) => server.close()));
}

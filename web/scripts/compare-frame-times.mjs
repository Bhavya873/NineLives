// Times the game, the training viewer and the crowd view of two builds in turns, so that load
// on the machine falls on both alike, and writes every run, the medians and their spread, what
// each page downloads and the physics step's time to one file in results/.
// Build each version with `npm run wasm:release` and `npm run build`, copy its dist folder
// aside, then `node scripts/compare-frame-times.mjs <before-dist> <before-commit>
// <after-dist> <after-commit> <result-name> [remark]`, where the remark says what else the
// machine was doing.
import { existsSync, writeFileSync } from 'node:fs';
import { loadavg } from 'node:os';
import { join, resolve } from 'node:path';

import { preview } from 'vite';

import { framesVerdict, LIMITS, phoneFramesVerdict } from '../bench/limits.ts';
import {
  CROWD_SCREENS,
  framesPerSecond,
  launchChromium,
  machineOf,
  measureCrowd,
  measureDownload,
  measureGame,
  measureViewer,
  PHONE_GAME_SCREEN,
} from './frame-timing.mjs';
import { compareRuns } from './frame-comparison.mjs';
import { measureTickMs } from './measure-tick.mjs';

const PAIRS = 5;
const SIDES = [
  { side: 'before', port: 4322 },
  { side: 'after', port: 4323 },
];
const USAGE =
  'Usage: node scripts/compare-frame-times.mjs <before-dist> <before-commit> <after-dist> <after-commit> <result-name> [remark]';

const [beforeDist, beforeCommit, afterDist, afterCommit, resultName, remark] =
  process.argv.slice(2);
if (![7, 8].includes(process.argv.length) || !/^[a-z0-9_]+$/.test(resultName)) {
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

/** One run's times in the form compareRuns reads, with the load it was taken under. */
function timed({ work_ms, interval_ms, pixel_ratio }) {
  return {
    frames_per_s: framesPerSecond(interval_ms),
    work_median_ms: work_ms.median,
    work_p95_ms: work_ms.p95,
    load_1m: Math.round(loadavg()[0] * 10) / 10,
    ...(pixel_ratio === undefined ? {} : { pixel_ratio }),
  };
}

/** One run of every case against one build. */
async function runCases(browser, url) {
  const runs = {
    game: timed(await measureGame(browser, url)),
    game_phone: timed(await measureGame(browser, url, PHONE_GAME_SCREEN)),
    viewer: timed(await measureViewer(browser, url)),
  };
  for (const screen of CROWD_SCREENS) {
    runs[`crowd_${screen.name}`] = timed(await measureCrowd(browser, url, screen));
  }
  return runs;
}

/** The pages whose downloads are counted, and the window each is opened in. */
const PAGES = {
  game: ['?play=1'],
  game_phone: ['?play=1', PHONE_GAME_SCREEN],
  viewer: ['viewer.html'],
  crowd: ['crowd.html'],
};

/** What each page downloads from one build. */
async function downloads(browser, url) {
  const entries = [];
  for (const [name, [path, screen]] of Object.entries(PAGES)) {
    entries.push([name, await measureDownload(browser, url, path, screen)]);
  }
  return Object.fromEntries(entries);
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
  const ticksMs = Array.from({ length: PAIRS }, () => Number(measureTickMs().toFixed(4)));
  ticksMs.sort((a, b) => a - b);
  const download = {};
  for (const { side, port } of SIDES) {
    download[side] = await downloads(browser, `http://localhost:${port}`);
  }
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
      name.endsWith('phone') ? phoneFramesVerdict : framesVerdict,
    ),
  ]);
  const result = {
    generated_by: 'web/scripts/compare-frame-times.mjs',
    note: [
      'Headed Chromium on this computer, before and after taking turns. game: the playground with ArrowUp held; game_phone and crowd_phone are phone-sized windows drawn by this computer, not a phone. viewer: every stage at once. physics_step_ms: one wasm tick in Node, the same code in both builds. spread: the lowest and highest run. change: "same" when the medians differ by no more than the wider spread. load_1m includes this script and its browser.',
      remark,
    ]
      .filter(Boolean)
      .join(' '),
    date: new Date().toISOString().slice(0, 10),
    commits: { before: beforeCommit, after: afterCommit },
    machine: machineOf(browser),
    pairs: PAIRS,
    limit: {
      frames_per_s: LIMITS.framesPerS,
      work_p95_ms: LIMITS.frameWorkP95Ms,
      phone: { frames_per_s: LIMITS.phoneFramesPerS, work_p95_ms: LIMITS.phoneFrameWorkP95Ms },
    },
    physics_step_ms: { median: ticksMs[Math.floor(PAIRS / 2)], runs: ticksMs },
    download,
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

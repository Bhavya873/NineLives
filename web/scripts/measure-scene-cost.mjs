// Names the costliest part of the game's and the training viewer's picture: times each page
// with one part left out at a time, in turns, and writes results/<result-name>.json.
// Run `npm run wasm:release` and `npm run build`, then
// `node scripts/measure-scene-cost.mjs <result-name> [remark]`, where the remark says what
// else the machine was doing.
import { execFileSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import { loadavg } from 'node:os';

import { preview } from 'vite';

import { costliestPart } from './frame-comparison.mjs';
import {
  framesPerSecond,
  launchChromium,
  machineOf,
  measureGame,
  measureViewer,
  GAME_SCREEN,
} from './frame-timing.mjs';
import { GAME_PARTS, VIEWER_PARTS } from './scene-parts.mjs';

const ROUNDS = 5;
const PORT = 4324;
const PAGES = {
  game: { measure: measureGame, parts: GAME_PARTS },
  viewer: { measure: measureViewer, parts: VIEWER_PARTS },
};

const [resultName, remark] = process.argv.slice(2);
if (process.argv.length > 4 || !/^[a-z0-9_]+$/.test(resultName ?? '')) {
  console.error('Usage: node scripts/measure-scene-cost.mjs <result-name> [remark]');
  process.exit(1);
}

/** One run with `part` left out. */
async function timed(browser, url, measure, part) {
  const { work_ms, interval_ms } = await measure(browser, url, GAME_SCREEN, part);
  return {
    frames_per_s: framesPerSecond(interval_ms),
    work_median_ms: work_ms.median,
    work_p95_ms: work_ms.p95,
    load_1m: Math.round(loadavg()[0] * 10) / 10,
  };
}

/** `ROUNDS` runs of every part of one page, each round starting at another part. */
async function timePage(browser, url, { measure, parts }) {
  const rounds = [];
  for (let round = 0; round < ROUNDS; round += 1) {
    const runs = {};
    for (let turn = 0; turn < parts.length; turn += 1) {
      const part = parts[(round + turn) % parts.length];
      console.log(`round ${round + 1} of ${ROUNDS}: without ${part}`);
      runs[part] = await timed(browser, url, measure, part);
    }
    rounds.push(runs);
  }
  return { ...costliestPart(rounds), rounds };
}

const server = await preview({ preview: { port: PORT, strictPort: true } });
let browser;
try {
  browser = await launchChromium();
  const pages = {};
  for (const [name, page] of Object.entries(PAGES)) {
    pages[name] = await timePage(browser, `http://localhost:${PORT}`, page);
  }
  const result = {
    generated_by: 'web/scripts/measure-scene-cost.mjs',
    note: [
      'Headed Chromium on this computer. Each page is timed with one part of its picture left out; saved_work_ms is how much less work the median frame then took, within a round. rest_of_scene is all that is not a car mesh: floor, sky, course, labels, thruster ports and flames. load_1m includes this script.',
      remark,
    ]
      .filter(Boolean)
      .join(' '),
    date: new Date().toISOString().slice(0, 10),
    commit: execFileSync('git', ['describe', '--always', '--dirty'], { encoding: 'utf8' }).trim(),
    machine: machineOf(browser),
    pages,
  };
  writeFileSync(
    new URL(`../../results/${resultName}.json`, import.meta.url),
    `${JSON.stringify(result, null, 2)}\n`,
  );
  for (const [name, { costliest, saved_work_ms }] of Object.entries(pages)) {
    console.log(name, costliest, JSON.stringify(saved_work_ms));
  }
} finally {
  await browser?.close();
  await server.close();
}

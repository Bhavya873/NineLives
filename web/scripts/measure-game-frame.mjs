// Times the real game's frames while the car drives in the playground, in a Chromium window, and
// stores them under `old` or `new` in results/game_frame_time.json, so one change to the look
// can be compared with what was there before. Run `npm run wasm:release` and `npm run build`
// first, then `node scripts/measure-game-frame.mjs old|new`.
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';

import { preview } from 'vite';

import { framesVerdict, LIMITS } from '../bench/limits.ts';
import {
  GAME_FRAMES,
  GAME_SCREEN,
  framesPerSecond,
  launchChromium,
  machineOf,
  measureGame,
} from './frame-timing.mjs';

const LOOKS = ['old', 'new'];
const PORT = 4321;
const RESULT_FILE = new URL('../../results/game_frame_time.json', import.meta.url);

const look = process.argv[2];
if (process.argv.length !== 3 || !LOOKS.includes(look)) {
  console.error(`Usage: node scripts/measure-game-frame.mjs ${LOOKS.join('|')}`);
  process.exit(1);
}

async function measure(browser) {
  const { gpu, canvas, drivenM, work_ms, interval_ms } = await measureGame(
    browser,
    `http://localhost:${PORT}`,
  );
  const framesPerS = framesPerSecond(interval_ms);
  const { cpu, os, browser: version } = machineOf(browser);
  const { width, height, deviceScaleFactor } = GAME_SCREEN;
  return {
    date: new Date().toISOString().slice(0, 10),
    commit: execFileSync('git', ['describe', '--always', '--dirty'], { encoding: 'utf8' }).trim(),
    machine: { cpu, gpu, os, browser: version },
    window: { width, height },
    device_scale_factor: deviceScaleFactor,
    canvas,
    frames: GAME_FRAMES,
    driven_m: drivenM,
    frames_per_s: framesPerS,
    work_ms,
    interval_ms,
    verdict: framesVerdict(framesPerS, work_ms.p95),
  };
}

const previous = existsSync(RESULT_FILE) ? JSON.parse(readFileSync(RESULT_FILE, 'utf8')) : {};
const server = await preview({ preview: { port: PORT, strictPort: true } });
const browser = await launchChromium();
try {
  const measured = await measure(browser);
  const result = {
    ...previous,
    generated_by: 'web/scripts/measure-game-frame.mjs',
    note: 'Headed Chromium on this computer, the game in the playground with ArrowUp held. work_ms: one frame of the game loop (physics, drawing, HUD), waiting for the GPU. interval_ms: time between animation frames.',
    limit: { frames_per_s: LIMITS.framesPerS, work_p95_ms: LIMITS.frameWorkP95Ms },
    [look]: measured,
  };
  writeFileSync(RESULT_FILE, `${JSON.stringify(result, null, 2)}\n`);
  console.log(JSON.stringify(measured, null, 2));
} finally {
  await browser.close();
  await server.close();
}

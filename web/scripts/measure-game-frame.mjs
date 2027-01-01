// Times the real game's frames while the car drives in the playground, in headless Chromium, and
// stores them under `old` or `new` in results/game_frame_time.json, so one change to the look
// can be compared with what was there before. Run `npm run wasm:release` and `npm run build`
// first, then `node scripts/measure-game-frame.mjs old|new`. Uses the machine's GPU on macOS.
// The browser window is shown: headless Chromium spaces animation frames unevenly here.
/* global window, document, performance -- the page callbacks run in the browser */
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { cpus, platform, release } from 'node:os';

import { chromium } from '@playwright/test';
import { preview } from 'vite';

import { framesVerdict, LIMITS } from '../bench/limits.ts';
import { summarizeTimes } from '../src/shared/frame-times.ts';

const LOOKS = ['old', 'new'];
/** Frames thrown away while shaders compile and the AI policy loads. */
const WARM_UP_FRAMES = 180;
const FRAMES = 600;
const PORT = 4321;
const SCREEN = { width: 1280, height: 800, deviceScaleFactor: 2 };
const RESULT_FILE = new URL('../../results/game_frame_time.json', import.meta.url);

const look = process.argv[2];
if (process.argv.length !== 3 || !LOOKS.includes(look)) {
  console.error(`Usage: node scripts/measure-game-frame.mjs ${LOOKS.join('|')}`);
  process.exit(1);
}

/**
 * Runs before the game's scripts: wraps requestAnimationFrame so each frame of the game loop
 * (physics, drawing and HUD) is timed until the GPU has finished it.
 */
function timeFrames({ warmUp, frames }) {
  const requestFrame = window.requestAnimationFrame.bind(window);
  const pixel = new Uint8Array(4);
  const times = { work: [], interval: [], recording: false };
  let seen = 0;
  let lastMs = 0;
  window.frameTimes = times;
  window.requestAnimationFrame = (callback) =>
    requestFrame((timeMs) => {
      const startMs = performance.now();
      callback(timeMs);
      if (!times.recording || times.work.length >= frames) {
        lastMs = timeMs;
        return;
      }
      const gl = document.querySelector('#game canvas').getContext('webgl2');
      // Reading a pixel back makes the CPU wait until the GPU has drawn the frame.
      gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
      if (seen >= warmUp) {
        times.work.push(performance.now() - startMs);
        times.interval.push(timeMs - lastMs);
      }
      seen += 1;
      lastMs = timeMs;
    });
}

async function measure(browser) {
  const { width, height, deviceScaleFactor } = SCREEN;
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()));
  await page.addInitScript(timeFrames, { warmUp: WARM_UP_FRAMES, frames: FRAMES });
  await page.goto(`http://localhost:${PORT}/?play=1`);
  await page.waitForFunction(() => window.ninelivesDebug?.started(), null, { polling: 100 });
  const start = await page.evaluate(() => {
    window.frameTimes.recording = true;
    return window.ninelivesDebug.chassisPose();
  });
  await page.keyboard.down('ArrowUp');
  // Polled on a timer: Playwright's own requestAnimationFrame polling would be timed as frames.
  await page.waitForFunction((frames) => window.frameTimes.work.length >= frames, FRAMES, {
    polling: 500,
    timeout: 120_000,
  });
  const run = await page.evaluate(() => {
    const gl = document.querySelector('#game canvas').getContext('webgl2');
    const info = gl.getExtension('WEBGL_debug_renderer_info');
    return {
      work: window.frameTimes.work,
      interval: window.frameTimes.interval,
      end: window.ninelivesDebug.chassisPose(),
      gpu: gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
      canvas: { width: gl.drawingBufferWidth, height: gl.drawingBufferHeight },
    };
  });
  await page.close();
  if (errors.length > 0) {
    throw new Error(`The game logged errors:\n${errors.join('\n')}`);
  }

  if (run.interval.includes(0)) {
    throw new Error('Two callbacks shared a frame, so the times are not one per game frame');
  }

  const interval = summarizeTimes(run.interval);
  const work = summarizeTimes(run.work);
  const framesPerS = Math.round(10_000 / interval.mean) / 10;
  return {
    date: new Date().toISOString().slice(0, 10),
    commit: execFileSync('git', ['describe', '--always', '--dirty'], { encoding: 'utf8' }).trim(),
    machine: {
      cpu: cpus()[0]?.model,
      gpu: run.gpu,
      os: `${platform()} ${release()}`,
      browser: browser.version(),
    },
    window: { width, height },
    device_scale_factor: deviceScaleFactor,
    canvas: run.canvas,
    frames: FRAMES,
    driven_m: Math.round(Math.hypot(run.end[0] - start[0], run.end[2] - start[2])),
    frames_per_s: framesPerS,
    work_ms: work,
    interval_ms: interval,
    verdict: framesVerdict(framesPerS, work.p95),
  };
}

const previous = existsSync(RESULT_FILE) ? JSON.parse(readFileSync(RESULT_FILE, 'utf8')) : {};
const server = await preview({ preview: { port: PORT, strictPort: true } });
const browser = await chromium.launch({
  headless: false,
  executablePath: process.env['PLAYWRIGHT_CHROMIUM_PATH'] || undefined,
  args: platform() === 'darwin' ? ['--use-angle=metal', '--enable-gpu'] : [],
});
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

// Times frames of the built game and crowd view in a shown Chromium window, for the
// measure-*-frame scripts. Uses the machine's GPU on macOS. The window is shown: headless
// Chromium spaces animation frames unevenly on some Macs.
/* global window, document, performance -- the page callbacks run in the browser */
import { cpus, platform, release } from 'node:os';

import { chromium } from '@playwright/test';

import { summarizeTimes } from '../src/shared/frame-times.ts';

/** Game frames thrown away while shaders compile and the AI policy loads. */
const GAME_WARM_UP_FRAMES = 180;
export const GAME_FRAMES = 600;
export const CROWD_FRAMES = 300;
export const GAME_SCREEN = { width: 1280, height: 800, deviceScaleFactor: 2 };
export const CROWD_SCREENS = [
  { name: 'phone', width: 375, height: 812, deviceScaleFactor: 2 },
  { name: 'laptop', width: 1280, height: 800, deviceScaleFactor: 2 },
];

export function launchChromium() {
  return chromium.launch({
    headless: false,
    executablePath: process.env['PLAYWRIGHT_CHROMIUM_PATH'] || undefined,
    args: platform() === 'darwin' ? ['--use-angle=metal', '--enable-gpu'] : [],
  });
}

export function machineOf(browser) {
  return { cpu: cpus()[0]?.model, os: `${platform()} ${release()}`, browser: browser.version() };
}

export function framesPerSecond(intervalMs) {
  return Math.round(10_000 / intervalMs.mean) / 10;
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

/** Drives the playground with ArrowUp held and times `GAME_FRAMES` frames of the game. */
export async function measureGame(browser, url) {
  const { width, height, deviceScaleFactor } = GAME_SCREEN;
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()));
  await page.addInitScript(timeFrames, { warmUp: GAME_WARM_UP_FRAMES, frames: GAME_FRAMES });
  await page.goto(`${url}/?play=1`);
  await page.waitForFunction(() => window.ninelivesDebug?.started(), null, { polling: 100 });
  const start = await page.evaluate(() => {
    window.frameTimes.recording = true;
    return window.ninelivesDebug.chassisPose();
  });
  await page.keyboard.down('ArrowUp');
  // Polled on a timer: Playwright's own requestAnimationFrame polling would be timed as frames.
  await page.waitForFunction((frames) => window.frameTimes.work.length >= frames, GAME_FRAMES, {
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
  return {
    gpu: run.gpu,
    canvas: run.canvas,
    drivenM: Math.round(Math.hypot(run.end[0] - start[0], run.end[2] - start[2])),
    work_ms: summarizeTimes(run.work),
    interval_ms: summarizeTimes(run.interval),
  };
}

/** Times `CROWD_FRAMES` frames of the crowd view in a window of `screen`'s size. */
export async function measureCrowd(browser, url, { width, height, deviceScaleFactor }) {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor });
  await page.goto(`${url}/crowd.html`);
  await page.waitForFunction(() => window.ninelivesCrowd);
  const times = await page.evaluate(
    (frames) => window.ninelivesCrowd.measure(frames),
    CROWD_FRAMES,
  );
  const drawn = await page.evaluate(() => ({
    cars: window.ninelivesCrowd.count(),
    draw_calls: window.ninelivesCrowd.drawCalls(),
    triangles: window.ninelivesCrowd.triangles(),
    gpu: window.ninelivesCrowd.gpu(),
  }));
  await page.close();
  return {
    ...drawn,
    work_ms: summarizeTimes(times.work),
    interval_ms: summarizeTimes(times.interval),
  };
}

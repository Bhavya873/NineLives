// Times frames of the built game, training viewer and crowd view in a shown Chromium window,
// and counts what each page downloads, for the measuring scripts. Uses the machine's GPU on
// macOS. The window is shown: headless
// Chromium spaces animation frames unevenly on some Macs.
/* global window, document, performance -- the page callbacks run in the browser */
import { cpus, platform, release } from 'node:os';

import { chromium } from '@playwright/test';

import { summarizeTimes } from '../src/shared/frame-times.ts';
import { gzippedBytes } from './gzip-size.mjs';
import { leavingOut } from './scene-parts.mjs';

/** Game frames thrown away while shaders compile and the AI policy loads. */
const GAME_WARM_UP_FRAMES = 180;
export const GAME_FRAMES = 600;
export const CROWD_FRAMES = 300;
/** Viewer frames thrown away once every stage has cars. */
const VIEWER_WARM_UP_FRAMES = 60;
const VIEWER_FRAMES = 300;
export const GAME_SCREEN = { width: 1280, height: 800, deviceScaleFactor: 2 };
/** A phone held sideways: touch, so the game draws what it draws for a phone. */
export const PHONE_GAME_SCREEN = {
  width: 844,
  height: 390,
  deviceScaleFactor: 2,
  isMobile: true,
  hasTouch: true,
};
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
function timeFrames({ warmUp, frames, canvas }) {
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
      const gl = document.querySelector(canvas).getContext('webgl2');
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

/** A page of `screen`'s size, with the errors it logs collected. */
async function openPage(browser, { width, height, ...options }) {
  const page = await browser.newPage({ viewport: { width, height }, ...options });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()));
  return { page, errors };
}

/** The frame times recorded by `timeFrames`, the canvas they drew and its GPU. */
function readFrames(page, canvas) {
  return page.evaluate((selector) => {
    const gl = document.querySelector(selector).getContext('webgl2');
    const info = gl.getExtension('WEBGL_debug_renderer_info');
    return {
      work: window.frameTimes.work,
      interval: window.frameTimes.interval,
      gpu: gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
      canvas: { width: gl.drawingBufferWidth, height: gl.drawingBufferHeight },
    };
  }, canvas);
}

/** Waits until `frames` frames are recorded. Polled on a timer: Playwright's own
 * requestAnimationFrame polling would be timed as frames. */
function recorded(page, frames) {
  return page.waitForFunction((count) => window.frameTimes.work.length >= count, frames, {
    polling: 500,
    timeout: 240_000,
  });
}

function summarizeRun(run, errors) {
  if (errors.length > 0) {
    throw new Error(`The page logged errors:\n${errors.join('\n')}`);
  }
  if (run.interval.includes(0)) {
    throw new Error('Two callbacks shared a frame, so the times are not one per frame');
  }
  return {
    gpu: run.gpu,
    canvas: run.canvas,
    work_ms: summarizeTimes(run.work),
    interval_ms: summarizeTimes(run.interval),
  };
}

/**
 * Waits until a page that asked for the car model draws it (its glass is there), so that the
 * simple shape's frames are not counted as the model's. `hook` names the page's test hook. A
 * build from before the model asks for none.
 */
async function modelDrawn(page, hook) {
  const asked = await page.evaluate(() =>
    performance.getEntriesByType('resource').some((entry) => entry.name.endsWith('.glb')),
  );
  if (!asked) return;
  await page.waitForFunction((name) => window[name].carRoles().includes('glass'), hook, {
    polling: 100,
  });
}

/** Drives the playground with ArrowUp held and times `GAME_FRAMES` frames of the game.
 * `without` names a part of the picture to leave out (scene-parts.mjs). */
export async function measureGame(browser, url, screen = GAME_SCREEN, without = 'nothing') {
  const { page, errors } = await openPage(browser, screen);
  const leaveOut = await leavingOut(page, without);
  const canvas = '#game canvas';
  await page.addInitScript(timeFrames, {
    warmUp: GAME_WARM_UP_FRAMES,
    frames: GAME_FRAMES,
    canvas,
  });
  await page.goto(`${url}/?play=1`);
  await page.waitForFunction(() => window.ninelivesDebug?.started(), null, { polling: 100 });
  // The car has its glass once its model is shown.
  await page.waitForFunction(() => window.ninelivesDebug.carMaterialTypes().length === 2, null, {
    polling: 100,
  });
  await leaveOut();
  const start = await page.evaluate(() => {
    window.frameTimes.recording = true;
    return window.ninelivesDebug.chassisPose();
  });
  await page.keyboard.down('ArrowUp');
  await recorded(page, GAME_FRAMES);
  const run = await readFrames(page, canvas);
  const end = await page.evaluate(() => window.ninelivesDebug.chassisPose());
  await page.close();
  return {
    ...summarizeRun(run, errors),
    drivenM: Math.round(Math.hypot(end[0] - start[0], end[2] - start[2])),
  };
}

/** Times `VIEWER_FRAMES` frames of the training viewer once every stage has its cars. The
 * viewer lowers its own pixel ratio when frames are slow, so the run records it. */
export async function measureViewer(browser, url, screen = GAME_SCREEN, without = 'nothing') {
  const { page, errors } = await openPage(browser, screen);
  const leaveOut = await leavingOut(page, without);
  const canvas = '#viewer canvas';
  await page.addInitScript(timeFrames, {
    warmUp: VIEWER_WARM_UP_FRAMES,
    frames: VIEWER_FRAMES,
    canvas,
  });
  await page.goto(`${url}/viewer.html`, { waitUntil: 'networkidle' });
  await page.waitForFunction(
    () => window.ninelivesViewer?.stages().every((stage) => stage.round >= 0),
    null,
    { polling: 100 },
  );
  await modelDrawn(page, 'ninelivesViewer');
  await leaveOut();
  await page.evaluate(() => {
    window.frameTimes.recording = true;
  });
  await recorded(page, VIEWER_FRAMES);
  const run = await readFrames(page, canvas);
  const pixelRatio = await page.evaluate(() => window.ninelivesViewer.pixelRatio());
  await page.close();
  return { ...summarizeRun(run, errors), pixel_ratio: pixelRatio };
}

/** What `path` downloads until the network is quiet, as sent with and without gzip (fonts
 * are sent as they are, deploy/nginx.conf.template). */
export async function measureDownload(browser, url, path, screen = GAME_SCREEN) {
  const { page, errors } = await openPage(browser, screen);
  const bodies = new Map();
  page.context().on('response', (response) => bodies.set(response.url(), response.body()));
  await page.goto(`${url}/${path}`, { waitUntil: 'networkidle' });
  let bytes = 0;
  let gzipBytes = 0;
  for (const [address, body] of bodies) {
    const content = await body;
    bytes += content.length;
    gzipBytes += address.endsWith('.woff2') ? content.length : gzippedBytes(content);
  }
  await page.close();
  if (errors.length > 0) {
    throw new Error(`${path} logged errors:\n${errors.join('\n')}`);
  }
  return { files: bodies.size, bytes, gzip_bytes: gzipBytes };
}

/** Times `CROWD_FRAMES` frames of the crowd view in a window of `screen`'s size. */
export async function measureCrowd(browser, url, { width, height, deviceScaleFactor }) {
  const { page, errors } = await openPage(browser, { width, height, deviceScaleFactor });
  await page.goto(`${url}/crowd.html`, { waitUntil: 'networkidle' });
  await page.waitForFunction(() => window.ninelivesCrowd);
  await modelDrawn(page, 'ninelivesCrowd');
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
  if (errors.length > 0) {
    throw new Error(`The crowd view logged errors:\n${errors.join('\n')}`);
  }
  return {
    ...drawn,
    work_ms: summarizeTimes(times.work),
    interval_ms: summarizeTimes(times.interval),
  };
}

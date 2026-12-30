// Runs the MuJoCo bench page (web/bench/) in headless Chromium, at full speed and with a 4x
// CPU slowdown, and in WebKit where it is installed, and writes
// results/mujoco_browser.json. It also builds the release game to compare wasm sizes, then
// puts the debug wasm back. Run `node scripts/measure-mujoco-browser.mjs` from web/.
/* global window, setTimeout, clearTimeout -- window is used by the page.evaluate callbacks */
import { execFileSync } from 'node:child_process';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { cpus, loadavg, platform, release } from 'node:os';
import { fileURLToPath } from 'node:url';

import { chromium, webkit } from '@playwright/test';
import { createServer } from 'vite';

import { framesVerdict, LIMITS, physicsVerdict, sizeVerdict } from '../bench/limits.ts';
import { gzippedBytes } from './gzip-size.mjs';

const SLOWDOWN = 4;
/** A worker slowed by less than this did not really get the CPU slowdown. */
const WORKER_SLOWED_FROM = 3;
const RUN_TIMEOUT_MS = 10 * 60 * 1000;
const WEB_DIR = fileURLToPath(new URL('..', import.meta.url));

const sizes = (path) => {
  const bytes = readFileSync(path);
  return { raw_bytes: bytes.length, gzip_bytes: gzippedBytes(bytes) };
};

function downloadSizes() {
  const packageDir = new URL('../node_modules/@mujoco/mujoco/', import.meta.url);
  const wasm = sizes(new URL('mujoco.wasm', packageDir));
  const loader = sizes(new URL('mujoco.js', packageDir));
  return {
    wasm,
    loader,
    total: {
      raw_bytes: wasm.raw_bytes + loader.raw_bytes,
      gzip_bytes: wasm.gzip_bytes + loader.gzip_bytes,
    },
  };
}

const npmRun = (script) => execFileSync('npm', ['run', script], { cwd: WEB_DIR, stdio: 'inherit' });

/** The release Rapier game's wasm, from a fresh production build. */
function rapierGameWasm() {
  try {
    npmRun('wasm:release');
    npmRun('build');
    const assets = new URL('../dist/assets/', import.meta.url);
    const files = readdirSync(assets).filter((name) => name.endsWith('.wasm'));
    if (files.length !== 1) {
      throw new Error(`Expected one wasm file in dist/assets, found ${files.length}`);
    }
    return sizes(new URL(files[0], assets));
  } finally {
    // The other checks and tests run against the debug wasm.
    npmRun('wasm');
  }
}

/** Calls the bench page's `method` in a fresh browser context, slowed `slowdown` times. */
async function onBenchPage(browser, url, slowdown, method, argument) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  try {
    const page = await context.newPage();
    if (slowdown > 1) {
      const session = await context.newCDPSession(page);
      await session.send('Emulation.setCPUThrottlingRate', { rate: slowdown });
    }
    await page.goto(`${url}bench/?manual`);
    await page.waitForFunction(() => window.mujocoBench, undefined, { timeout: 60_000 });
    let timer;
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(
        () => reject(new Error(`${method} did not finish in ${RUN_TIMEOUT_MS / 1000} s`)),
        RUN_TIMEOUT_MS,
      );
    });
    const result = page.evaluate(
      ([name, value]) => window.mujocoBench[name](value),
      [method, argument],
    );
    return await Promise.race([result, timeout]).finally(() => clearTimeout(timer));
  } finally {
    await context.close();
  }
}

const ratio = (slowed, full) => Math.round((slowed / full) * 100) / 100;

function verdicts(report) {
  return {
    physics: Object.fromEntries(
      report.speed.map((row) => [row.cars, physicsVerdict(row.steps_per_s_per_car)]),
    ),
    frames: framesVerdict(report.frames.frames_per_s, report.frames.work_ms.p95),
  };
}

async function measureBrowser(name, browser, url) {
  // The dev server compiles each module when first asked; do that before any timing.
  await onBenchPage(browser, url, 1, 'spin');
  const fullSpin = await onBenchPage(browser, url, 1, 'spin');
  const report = await onBenchPage(browser, url, 1, 'run', 'worker');
  const full = {
    browser: name,
    version: browser.version(),
    slowdown: 1,
    spin_ms: fullSpin,
    ...report,
    verdicts: verdicts(report),
  };
  if (name !== 'chromium') {
    return [full];
  }
  const spin = await onBenchPage(browser, url, SLOWDOWN, 'spin');
  const measured = {
    main: ratio(spin.main, fullSpin.main),
    worker: ratio(spin.worker, fullSpin.worker),
  };
  const stepOn = measured.worker >= WORKER_SLOWED_FROM ? 'worker' : 'main';
  const slowed = await onBenchPage(browser, url, SLOWDOWN, 'run', stepOn);
  return [
    full,
    {
      browser: name,
      version: browser.version(),
      slowdown: SLOWDOWN,
      spin_ms: spin,
      measured_slowdown: measured,
      frame_test_worker_slowed: measured.worker >= WORKER_SLOWED_FROM,
      ...slowed,
      verdicts: verdicts(slowed),
    },
  ];
}

async function launchAndMeasure(name, type, url, options = {}) {
  if (!options.executablePath && !existsSync(type.executablePath())) {
    return [{ browser: name, status: 'not installed' }];
  }
  const browser = await type.launch(options);
  try {
    return await measureBrowser(name, browser, url);
  } finally {
    await browser.close();
  }
}

const loadAtStart = loadavg()[0];
const rapier = rapierGameWasm();
const download = downloadSizes();
const server = await createServer({ root: WEB_DIR, server: { port: 5199 }, logLevel: 'warn' });
await server.listen();
let runs;
try {
  const url = server.resolvedUrls.local[0];
  runs = [
    ...(await launchAndMeasure('chromium', chromium, url, {
      executablePath: process.env['PLAYWRIGHT_CHROMIUM_PATH'] || undefined,
      args: platform() === 'darwin' ? ['--use-angle=metal', '--enable-gpu'] : [],
    })),
    ...(await launchAndMeasure('webkit', webkit, url)),
  ];
} finally {
  await server.close();
}

const result = {
  generated_by: 'web/scripts/measure-mujoco-browser.mjs',
  note:
    'Times mj_step on flat ground, with @mujoco/mujoco 4.2.0 single-thread. It leaves out the ' +
    "car's own rules (valves, air, drag, steering), the controller and the tracks. Headless " +
    'browsers on this computer, served locally by the Vite dev server: load time is not a ' +
    'network download. No phone was tested.',
  date: new Date().toISOString().slice(0, 10),
  machine: {
    cpu: cpus()[0]?.model,
    logical_cores: cpus().length,
    os: `${platform()} ${release()}`,
    load_average_1min: {
      at_start: Math.round(loadAtStart * 10) / 10,
      at_end: Math.round(loadavg()[0] * 10) / 10,
    },
  },
  limits: LIMITS,
  download,
  size_verdict: sizeVerdict(download.wasm.gzip_bytes),
  rapier_game_wasm: rapier,
  runs,
};
writeFileSync(
  new URL('../../results/mujoco_browser.json', import.meta.url),
  `${JSON.stringify(result, null, 2)}\n`,
);
console.log(JSON.stringify(result, null, 2));

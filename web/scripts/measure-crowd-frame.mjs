// Times the crowd view's frames in headless Chromium and writes
// results/crowd_view_frame_time.json. Run `npm run build` first, then
// `node scripts/measure-crowd-frame.mjs`. Uses the machine's GPU on macOS.
/* global window -- the page.evaluate callbacks run in the browser */
import { writeFileSync } from 'node:fs';
import { cpus, platform, release } from 'node:os';

import { chromium } from '@playwright/test';
import { preview } from 'vite';

const FRAMES = 300;
const PORT = 4319;
const SCREENS = [
  { name: 'phone', width: 375, height: 812, deviceScaleFactor: 2 },
  { name: 'laptop', width: 1280, height: 800, deviceScaleFactor: 2 },
];

const round = (value) => Math.round(value * 100) / 100;

function summary(times) {
  const sorted = [...times].sort((a, b) => a - b);
  const at = (share) => sorted[Math.min(sorted.length - 1, Math.floor(share * sorted.length))];
  const mean = times.reduce((sum, value) => sum + value, 0) / times.length;
  return { mean: round(mean), median: round(at(0.5)), p95: round(at(0.95)), max: round(at(1)) };
}

const server = await preview({ preview: { port: PORT, strictPort: true } });
const browser = await chromium.launch({
  executablePath: process.env['PLAYWRIGHT_CHROMIUM_PATH'] || undefined,
  args: platform() === 'darwin' ? ['--use-angle=metal', '--enable-gpu'] : [],
});

const screens = [];
for (const { name, width, height, deviceScaleFactor } of SCREENS) {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor });
  await page.goto(`http://localhost:${PORT}/crowd.html`);
  await page.waitForFunction(() => window.ninelivesCrowd);
  const times = await page.evaluate((frames) => window.ninelivesCrowd.measure(frames), FRAMES);
  const drawn = await page.evaluate(() => ({
    cars: window.ninelivesCrowd.count(),
    draw_calls: window.ninelivesCrowd.drawCalls(),
    triangles: window.ninelivesCrowd.triangles(),
    gpu: window.ninelivesCrowd.gpu(),
  }));
  screens.push({
    name,
    width,
    height,
    device_scale_factor: deviceScaleFactor,
    ...drawn,
    work_ms: summary(times.work),
    interval_ms: summary(times.interval),
  });
  await page.close();
}

const result = {
  generated_by: 'web/scripts/measure-crowd-frame.mjs',
  note: 'Headless Chromium on this computer; the phone row is a phone-sized window, not a phone. work_ms: update and draw, waiting for the GPU. interval_ms: time between animation frames.',
  date: new Date().toISOString().slice(0, 10),
  machine: { cpu: cpus()[0]?.model, os: `${platform()} ${release()}`, browser: browser.version() },
  frames: FRAMES,
  screens,
};
await browser.close();
await server.close();
writeFileSync(
  new URL('../../results/crowd_view_frame_time.json', import.meta.url),
  `${JSON.stringify(result, null, 2)}\n`,
);
console.log(JSON.stringify(screens, null, 2));

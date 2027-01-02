// Times the crowd view's frames in a shown Chromium window and writes
// results/crowd_view_frame_time.json. Run `npm run build` first, then
// `node scripts/measure-crowd-frame.mjs`.
import { writeFileSync } from 'node:fs';

import { preview } from 'vite';

import {
  CROWD_FRAMES,
  CROWD_SCREENS,
  launchChromium,
  machineOf,
  measureCrowd,
} from './frame-timing.mjs';

const PORT = 4319;
const RESULT_FILE = new URL('../../results/crowd_view_frame_time.json', import.meta.url);

const server = await preview({ preview: { port: PORT, strictPort: true } });
const browser = await launchChromium();
try {
  const screens = [];
  for (const screen of CROWD_SCREENS) {
    const { name, width, height, deviceScaleFactor } = screen;
    const measured = await measureCrowd(browser, `http://localhost:${PORT}`, screen);
    screens.push({
      name,
      width,
      height,
      device_scale_factor: deviceScaleFactor,
      ...measured,
    });
  }
  const result = {
    generated_by: 'web/scripts/measure-crowd-frame.mjs',
    note: 'Headed Chromium on this computer; the phone row is a phone-sized window, not a phone. work_ms: update and draw, waiting for the GPU. interval_ms: time between animation frames.',
    date: new Date().toISOString().slice(0, 10),
    machine: machineOf(browser),
    frames: CROWD_FRAMES,
    screens,
  };
  writeFileSync(RESULT_FILE, `${JSON.stringify(result, null, 2)}\n`);
  console.log(JSON.stringify(screens, null, 2));
} finally {
  await browser.close();
  await server.close();
}

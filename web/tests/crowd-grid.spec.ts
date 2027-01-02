// The crowd view (crowd.html) at phone width: all 256 cars are drawn with a few instanced
// draw calls, nothing overflows, drops finish, and nothing logs an error.
import { expect, test } from '@playwright/test';

import { collectConsoleErrors } from './console-errors.ts';

interface CrowdHook {
  count: () => number;
  drawCalls: () => number;
  tally: () => { flying: number; landed: number; crashed: number };
}

const hookOf = () => (window as unknown as { ninelivesCrowd: CrowdHook }).ninelivesCrowd;

test.use({ viewport: { width: 375, height: 812 } });

test('256 cars are drawn at 375 px', async ({ page }) => {
  test.setTimeout(180_000);
  const consoleErrors = collectConsoleErrors(page);

  await page.goto('/crowd.html');

  await expect(page.locator('#crowd-status')).toContainText('256 cars', { timeout: 60_000 });
  await expect(page.locator('#crowd-tally')).toContainText('landed', { timeout: 60_000 });
  const hook = await page.evaluateHandle(hookOf);
  const seen = await hook.evaluate((crowd) => ({
    count: crowd.count(),
    drawCalls: crowd.drawCalls(),
    tally: crowd.tally(),
  }));
  expect(seen.count).toBe(256);
  expect(seen.tally.flying + seen.tally.landed + seen.tally.crashed).toBe(256);
  // 5 body parts, the wheels' tyres and rims, the pads, the floor and the sky.
  expect(seen.drawCalls).toBeLessThanOrEqual(11);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  const head = await page.locator('#crowd-head').boundingBox();
  expect(head && head.x + head.width).toBeLessThanOrEqual(375);
  expect(consoleErrors).toEqual([]);
});

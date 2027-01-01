// The console check the other specs lean on: it has to catch a three.js warning.
import { expect, test } from '@playwright/test';

import { collectConsoleErrors } from './console-errors.ts';

test('collects errors and three.js warnings, and no other messages', async ({ page }) => {
  const collected = collectConsoleErrors(page);

  await page.evaluate(() => {
    console.log('THREE.Log: fine');
    console.warn('GPU stall due to ReadPixels');
    console.warn('THREE.WebGLRenderer: something is wrong');
    console.error('broken');
  });

  await expect.poll(() => collected).toEqual(['THREE.WebGLRenderer: something is wrong', 'broken']);
});

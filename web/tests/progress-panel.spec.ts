// The crowd view's side panel: it shows what the progress file says and nothing else, says so
// when the file is missing or partial, and keeps the page laid out at three screen sizes.
import { type Page, expect, test } from '@playwright/test';

import { collectConsoleErrors } from './console-errors.ts';

const FILE = '**/crowd/progress.json';

// Without a GPU each frame of 256 cars is slow to draw, so the page answers slowly.
test.describe.configure({ timeout: 180_000 });

const unusual = {
  format: 'ninelives-progress',
  version: 1,
  sample: false,
  iteration: 7351,
  steps_per_second: 918273,
  scores: [
    { iteration: 0, success_rate: 0.037 },
    { iteration: 7351, success_rate: 0.913 },
  ],
  best_trial: { change: '<b>widen the critic</b>', success_rate: 0.871 },
};

const serve = (page: Page, body: string, status = 200) =>
  page.route(FILE, (route) => route.fulfill({ status, contentType: 'application/json', body }));

/** The page's own text holds no broken values, and the crowd beside the panel still runs. */
async function expectCleanAndFlying(page: Page): Promise<void> {
  await expect(page.locator('#crowd-status')).toContainText('256 cars', { timeout: 60_000 });
  expect(await page.locator('body').innerText()).not.toMatch(/NaN|undefined/);
}

test('the panel shows exactly what the file says', async ({ page }) => {
  const consoleErrors = collectConsoleErrors(page);
  await serve(page, JSON.stringify(unusual));
  await page.goto('/crowd.html');

  await expect(page.locator('#progress-iteration')).toHaveText('7,351');
  await expect(page.locator('#progress-speed')).toHaveText('918,273');
  await expect(page.getByRole('img')).toHaveAccessibleName(
    'From 3.7% at iteration 0 to 91.3% at iteration 7,351',
  );
  await expect(page.locator('#progress-best-rate')).toHaveText('87.1%');
  await expect(page.locator('#progress-best-change')).toHaveText('<b>widen the critic</b>');
  await expect(page.locator('#progress-sample')).toBeHidden();
  await expect(page.locator('#progress-message')).toBeHidden();
  await expectCleanAndFlying(page);
  expect(consoleErrors).toEqual([]);
});

test('the committed file is marked as sample data', async ({ page }) => {
  await page.goto('/crowd.html');
  await expect(page.getByText('Sample data, not a training run')).toBeVisible();
});

const unreadable = [
  ['a missing file', 404, '', 'No progress file found.'],
  [
    'a cut-off file',
    200,
    '{"format": "ninel',
    'The progress file could not be read. It is not complete JSON.',
  ],
  ['a server error', 500, '', 'The progress file could not be read. The server answered 500.'],
] as const;

for (const [name, status, body, message] of unreadable) {
  test(`${name} is explained and no figures are shown`, async ({ page }) => {
    await serve(page, body, status);
    await page.goto('/crowd.html');
    await expect(page.locator('#progress-message')).toHaveText(message);
    await expect(page.locator('#progress-body')).toBeHidden();
    await expectCleanAndFlying(page);
  });
}

test('a fetch that fails is explained', async ({ page }) => {
  await page.route(FILE, (route) => route.abort());
  await page.goto('/crowd.html');
  await expect(page.locator('#progress-message')).toHaveText(
    'The progress file could not be read. It could not be fetched.',
  );
  await expectCleanAndFlying(page);
});

test("a preview server's page in place of the file counts as missing", async ({ page }) => {
  await page.route(FILE, (route) =>
    route.fulfill({ contentType: 'text/html', body: '<!doctype html>' }),
  );
  await page.goto('/crowd.html');
  await expect(page.locator('#progress-message')).toHaveText('No progress file found.');
});

test('a partial file shows the fields it has', async ({ page }) => {
  await serve(
    page,
    JSON.stringify({
      ...unusual,
      steps_per_second: undefined,
      scores: [{ iteration: 1, success_rate: 2 }],
      best_trial: null,
    }),
  );
  await page.goto('/crowd.html');
  await expect(page.locator('#progress-iteration')).toHaveText('7,351');
  await expect(page.locator('#progress-speed')).toHaveText('Not recorded');
  await expect(page.locator('#progress-chart')).toHaveText('No scores yet');
  await expect(page.locator('#progress-skipped')).toHaveText('1 invalid score point skipped');
  await expect(page.locator('#progress-best-rate')).toHaveText('No trial kept yet');
  await expect(page.locator('#progress-best-unit')).toBeHidden();
  await expectCleanAndFlying(page);
});

for (const [width, height] of [
  [1280, 800],
  [375, 812],
  [844, 390],
] as const) {
  test(`at ${width}x${height} the panel stays clear of the cars`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await page.goto('/crowd.html');
    await expect(page.locator('#progress-chart svg')).toBeVisible();
    await expect(page.locator('#crowd-status')).toContainText('256 cars', { timeout: 60_000 });

    const seen = await page.evaluate(() => {
      const box = (selector: string) => document.querySelector(selector)!.getBoundingClientRect();
      const sizes = [...document.body.querySelectorAll('*')]
        .filter((element) =>
          [...element.childNodes].some(
            (node) => node.nodeType === Node.TEXT_NODE && node.textContent!.trim() !== '',
          ),
        )
        .filter((element) => element.getClientRects().length > 0)
        .map((element) => parseFloat(getComputedStyle(element).fontSize));
      return {
        scrollWidth: document.documentElement.scrollWidth,
        panelOverflow: document.querySelector('#progress')!.scrollWidth - box('#progress').width,
        sizes: [...new Set(sizes)],
        crowd: box('#crowd'),
        canvas: box('#crowd canvas'),
        words: [box('#crowd-head'), box('#progress')],
      };
    });

    expect(seen.scrollWidth).toBeLessThanOrEqual(width);
    expect(seen.panelOverflow).toBeLessThanOrEqual(0);
    expect(seen.sizes.length).toBeLessThanOrEqual(5);
    expect(Math.min(...seen.sizes)).toBeGreaterThanOrEqual(13);
    expect(seen.canvas.width).toBeCloseTo(seen.crowd.width, 0);
    expect(seen.canvas.height).toBeCloseTo(seen.crowd.height, 0);
    expect(seen.crowd.height).toBeGreaterThanOrEqual(height * 0.35);
    for (const words of seen.words) {
      const clear =
        words.left >= seen.canvas.right - 1 ||
        words.top >= seen.canvas.bottom - 1 ||
        words.bottom <= seen.canvas.top + 1;
      expect(clear).toBe(true);
    }
  });
}

// The licensed car model on the built pages (SPEC §11.4): when it cannot be fetched the
// collision shape stays and the page says so once, and the Runs page draws it only on request.
import { expect, test, type Page } from '@playwright/test';

import { collectConsoleErrors } from './console-errors.ts';

/** Generous limit for slow CI machines. */
const SLOW_MACHINE_TIMEOUT_MS = 60_000;
/** Chromium's own report of the request this test cuts. */
const CUT_REQUEST = /Failed to load resource/;

interface GameHook {
  chassisPose: () => number[];
  carMaterialTypes: () => string[];
}

const readGame = (page: Page) =>
  page.evaluate(() => {
    const hook = (window as unknown as { ninelivesDebug?: GameHook }).ninelivesDebug;
    return hook ? { pose: hook.chassisPose(), materials: hook.carMaterialTypes() } : null;
  });

test('with the model blocked, the game drives its collision shape and says so once', async ({
  page,
}) => {
  test.setTimeout(2 * SLOW_MACHINE_TIMEOUT_MS);
  const errors = collectConsoleErrors(page);
  await page.route('**/car/*.glb', (route) => route.abort());

  await page.goto('/?play=1&world=flat');
  await expect
    .poll(() => errors.filter((error) => !CUT_REQUEST.test(error)), {
      timeout: SLOW_MACHINE_TIMEOUT_MS,
    })
    .toHaveLength(1);
  const start = await readGame(page);
  // The collision shape is painted and has no glass.
  expect(start?.materials).toEqual(['MeshPhysicalMaterial']);
  await page.keyboard.down('ArrowUp');
  await expect
    .poll(
      async () => {
        const now = await readGame(page);
        return Math.hypot(now!.pose[0]! - start!.pose[0]!, now!.pose[2]! - start!.pose[2]!);
      },
      { timeout: SLOW_MACHINE_TIMEOUT_MS },
    )
    .toBeGreaterThan(3);

  const reports = errors.filter((error) => !CUT_REQUEST.test(error));
  expect(reports).toHaveLength(1);
  expect(reports[0]).toContain('the car model did not load');
});

test('with the model blocked, the crowd view still draws its 256 cars', async ({ page }) => {
  test.setTimeout(2 * SLOW_MACHINE_TIMEOUT_MS);
  const errors = collectConsoleErrors(page);
  await page.route('**/car/*.glb', (route) => route.abort());

  await page.goto('/crowd.html');
  await expect
    .poll(() => errors.filter((error) => !CUT_REQUEST.test(error)), {
      timeout: SLOW_MACHINE_TIMEOUT_MS,
    })
    .toEqual([expect.stringContaining('the car model did not load')]);
  await expect(page.locator('#crowd-tally')).toContainText('landed');
  const triangles = await page.evaluate(() =>
    (
      window as unknown as { ninelivesCrowd: { triangles: () => number } }
    ).ninelivesCrowd.triangles(),
  );
  expect(triangles).toBeGreaterThan(0);
});

/** What a crowd's car is drawn with; empty until the page has set up its cars. */
const carRoles = (page: Page) =>
  page.evaluate(() => {
    const hook = (window as unknown as { ninelivesViewer?: { carRoles: () => string[] } })
      .ninelivesViewer;
    return hook ? hook.carRoles().sort() : [];
  });

test('the training viewer shows the collision shape until the model has loaded', async ({
  page,
}) => {
  test.setTimeout(3 * SLOW_MACHINE_TIMEOUT_MS);
  const errors = collectConsoleErrors(page);
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route('**/car/*.glb', async (route) => {
    await held;
    await route.continue();
  });

  await page.goto('/viewer.html');
  await expect
    .poll(() => carRoles(page), { timeout: 2 * SLOW_MACHINE_TIMEOUT_MS })
    .toEqual(['paint', 'tyre']);
  release();

  await expect.poll(() => carRoles(page), { timeout: SLOW_MACHINE_TIMEOUT_MS }).toContain('glass');
  expect(errors).toEqual([]);
});

test('with the model blocked, the Runs page says so and lets the visitor ask again', async ({
  page,
}) => {
  test.setTimeout(2 * SLOW_MACHINE_TIMEOUT_MS);
  let asked = 0;
  await page.route('**/car/*.glb', (route) => {
    asked += 1;
    return route.abort();
  });

  await page.goto('/runs.html');
  await expect(page.locator('#scene')).toHaveAttribute('data-step', /\d+/, {
    timeout: SLOW_MACHINE_TIMEOUT_MS,
  });
  const button = page.getByRole('button', { name: 'Car model' });
  const problem = page.locator('#model-problem');
  await expect(problem).toBeHidden();

  for (const attempt of [1, 2]) {
    await button.click();
    await expect.poll(() => asked, { timeout: SLOW_MACHINE_TIMEOUT_MS }).toBe(attempt);
    await expect(problem).toBeVisible();
    await expect(button).toHaveAttribute('aria-pressed', 'false');
    await expect(page.locator('#credit')).toBeHidden();
  }
});

test('the Runs page draws the model and its credit only once asked', async ({ page }) => {
  test.setTimeout(2 * SLOW_MACHINE_TIMEOUT_MS);
  const errors = collectConsoleErrors(page);
  const models: string[] = [];
  page.on('request', (request) => request.url().endsWith('.glb') && models.push(request.url()));

  await page.goto('/runs.html');
  await expect(page.locator('#scene')).toHaveAttribute('data-step', /\d+/, {
    timeout: SLOW_MACHINE_TIMEOUT_MS,
  });
  const button = page.getByRole('button', { name: 'Car model' });
  await expect(button).toHaveAttribute('aria-pressed', 'false');
  await expect(page.locator('#credit')).toBeHidden();
  expect(models).toEqual([]);

  await button.click();
  await expect(button).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#credit')).toContainText('drcollect');
  await expect.poll(() => models, { timeout: SLOW_MACHINE_TIMEOUT_MS }).toHaveLength(1);
  expect(errors).toEqual([]);
});

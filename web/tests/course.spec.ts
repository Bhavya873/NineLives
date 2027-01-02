// The world in the browser (SPEC §7.11): a plain visit opens in the playground, and
// ?world=flat in the empty arena.
import { expect, test, type Page } from '@playwright/test';

import { collectConsoleErrors } from './console-errors.ts';

/** Generous limit for slow CI machines. */
const SLOW_MACHINE_TIMEOUT_MS = 60_000;

interface CourseDebugHook {
  courseMeshCount: () => number;
  checkpointCount: () => number;
}

/** Reads one course value through the debug hook, or NaN before the game has started. */
async function readCourse(page: Page, what: 'meshes' | 'checkpoints'): Promise<number> {
  return page.evaluate((key) => {
    const hook = (window as unknown as { ninelivesDebug?: CourseDebugHook }).ninelivesDebug;
    if (!hook) {
      return Number.NaN;
    }
    return key === 'meshes' ? hook.courseMeshCount() : hook.checkpointCount();
  }, what);
}

async function readCarMaterialTypes(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    (
      window as unknown as { ninelivesDebug: { carMaterialTypes: () => string[] } }
    ).ninelivesDebug.carMaterialTypes(),
  );
}

test('free driving opens in the playground, and ?world=flat in the empty arena', async ({
  page,
}) => {
  test.setTimeout(2 * SLOW_MACHINE_TIMEOUT_MS);
  const consoleErrors = collectConsoleErrors(page);

  await page.goto('/?play=1');
  await expect
    .poll(() => readCourse(page, 'meshes'), { timeout: SLOW_MACHINE_TIMEOUT_MS })
    .toBeGreaterThan(80);
  // The playground's 50 parked cars merge into at most four vehicle meshes (one per type), not 50 boxes.
  expect(await readCourse(page, 'meshes')).toBeLessThan(100);
  expect(await readCourse(page, 'checkpoints')).toBe(0);
  // The game's own car is the glossy one; the views with many cars are tested in tests-node.
  // Its glass arrives with the model, which loads behind the game.
  await expect
    .poll(() => readCarMaterialTypes(page), { timeout: SLOW_MACHINE_TIMEOUT_MS })
    .toEqual(['MeshPhysicalMaterial', 'MeshPhysicalMaterial']);

  await page.goto('/?play=1&world=flat');
  await expect.poll(() => readCourse(page, 'meshes'), { timeout: SLOW_MACHINE_TIMEOUT_MS }).toBe(0);
  expect(consoleErrors).toEqual([]);
});

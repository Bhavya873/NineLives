// The viewer's layout promises: on a phone one stage shows at a time with nothing over its
// picture, every view frames its cars at every window size, and the text stays readable.
import { type Page, expect, test } from '@playwright/test';

/** Each stage worker builds its crowds before the first poses, slow with the debug wasm. */
const CROWD_BUILD_TIMEOUT_MS = 180_000;
const MIN_TOUCH_TARGET_PX = 44;
const MIN_FONT_PX = 13;

interface StageReading {
  arena: string;
  rows: number;
  visible: boolean;
  share: { width: number; height: number };
  lagM: number;
}

function readStages(page: Page): Promise<StageReading[]> {
  return page.evaluate(() => {
    const hook = (window as unknown as { ninelivesViewer?: { stages: () => StageReading[] } })
      .ninelivesViewer;
    return hook ? hook.stages() : [];
  });
}

/** Waits until every visible stage has posted its cars. */
async function waitForCars(page: Page): Promise<void> {
  await expect
    .poll(
      async () => {
        const shown = (await readStages(page)).filter((stage) => stage.visible);
        return shown.length > 0 && shown.every((stage) => stage.rows === 8);
      },
      { timeout: CROWD_BUILD_TIMEOUT_MS },
    )
    .toBe(true);
}

/** Every element that draws over the canvas, and every sampled point where something other
 * than the canvas is on top. */
function coveringTheCanvas(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const canvas = document.querySelector('#viewer canvas');
    if (!canvas) {
      return ['no canvas'];
    }
    const area = canvas.getBoundingClientRect();
    const found = new Set<string>();
    const name = (element: Element) => `${element.tagName}#${element.id}.${element.className}`;
    for (const element of document.querySelectorAll('body *')) {
      if (element === canvas || element.contains(canvas)) {
        continue;
      }
      const box = element.getBoundingClientRect();
      // Boxes in the scrolling column are clipped to it.
      const clip = element.closest('#viewer-side')?.getBoundingClientRect();
      const top = Math.max(box.top, clip?.top ?? box.top);
      const bottom = Math.min(box.bottom, clip?.bottom ?? box.bottom);
      const wide = Math.min(box.right, area.right) - Math.max(box.left, area.left);
      const tall = Math.min(bottom, area.bottom) - Math.max(top, area.top);
      // The empty layer that holds the title strips lies over the stage but paints nothing.
      if (element.id !== 'viewer-panels' && box.width > 0 && wide > 0.5 && tall > 0.5) {
        found.add(name(element));
      }
    }
    for (let i = 0; i < 10; i += 1) {
      for (let j = 0; j < 10; j += 1) {
        const x = area.left + ((i + 0.5) * area.width) / 10;
        const y = area.top + ((j + 0.5) * area.height) / 10;
        const top = document.elementFromPoint(x, y);
        if (top && top !== canvas) {
          found.add(name(top));
        }
      }
    }
    return [...found];
  });
}

/** What a picture leaves out, said under its title in every layout. */
const NOTES: Record<string, string> = {
  'Flat drop': 'Sideways travel is not shown.',
  'On its side': 'Sideways travel is not shown.',
  Course: 'Same drives, so cars overlap.',
};

/** The view called `name` shows its note whole, or has none. */
async function expectNote(page: Page, name: string): Promise<void> {
  const note = page.locator('.panel-title', { hasText: name }).locator('.panel-note');
  const text = NOTES[name];
  if (text === undefined) {
    await expect(note).toHaveText('');
    return;
  }
  await expect(note).toHaveText(text);
  await expect(note).toBeVisible();
  const cut = await note.evaluate((element) => {
    const strip = element.parentElement?.getBoundingClientRect().bottom ?? 0;
    return (
      element.scrollWidth > element.clientWidth + 1 ||
      element.getBoundingClientRect().bottom > strip
    );
  });
  expect(cut, `the note on ${name} is cut off`).toBe(false);
}

for (const size of [
  { width: 1280, height: 800 },
  { width: 768, height: 1024 },
  { width: 844, height: 390 },
  { width: 667, height: 375 },
]) {
  test(`all stages at ${size.width}x${size.height} say what is not shown`, async ({ page }) => {
    test.setTimeout(2 * CROWD_BUILD_TIMEOUT_MS);
    await page.setViewportSize(size);
    await page.goto('/viewer.html');
    await expect(page.locator('.panel-title:visible')).toHaveCount(5, {
      timeout: CROWD_BUILD_TIMEOUT_MS,
    });
    for (const name of Object.keys(NOTES)) {
      await expectNote(page, name);
    }
  });
}

test.describe('1280x800 table and focused grid', () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the table's five stages show without scrolling", async ({ page }) => {
    await page.goto('/viewer.html');
    const rows = page.locator('#viewer-board tr');
    await expect(rows).toHaveCount(6, { timeout: CROWD_BUILD_TIMEOUT_MS });
    const bottom = (await rows.last().boundingBox()) ?? { y: Infinity, height: 0 };
    expect(bottom.y + bottom.height).toBeLessThanOrEqual(800);
  });

  test('a focused drop grid fills its view, drop included', async ({ page }) => {
    test.setTimeout(2 * CROWD_BUILD_TIMEOUT_MS);
    await page.goto('/viewer.html?arena=side');
    await waitForCars(page);
    const side = (await readStages(page)).find((stage) => stage.arena === 'side');
    expect(side?.share.width ?? 0).toBeGreaterThan(0.72);
    expect(side?.share.height ?? 0).toBeGreaterThan(0.65);
  });
});

/** The largest the course camera trailed its cars over a second or two of driving. */
async function largestLag(page: Page): Promise<number> {
  await page.goto('/viewer.html?arena=driving');
  await waitForCars(page);
  let largest = 0;
  for (let sample = 0; sample < 20; sample += 1) {
    await page.waitForTimeout(100);
    const course = (await readStages(page)).find((stage) => stage.arena === 'driving');
    largest = Math.max(largest, course?.lagM ?? 0);
  }
  return largest;
}

test('reduced motion stops the camera easing', async ({ page }) => {
  test.setTimeout(3 * CROWD_BUILD_TIMEOUT_MS);
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  expect(await largestLag(page), 'the camera eases after the cars').toBeGreaterThan(0);
  await page.emulateMedia({ reducedMotion: 'reduce' });
  expect(await largestLag(page), 'the camera stays on the cars').toBe(0);
});

test('the viewer and the crowd view link to each other, with no errors', async ({ page }) => {
  test.setTimeout(2 * CROWD_BUILD_TIMEOUT_MS);
  const failed: string[] = [];
  page.on('response', (response) => response.status() >= 400 && failed.push(response.url()));
  await page.goto('/viewer.html');
  await page.getByRole('link', { name: 'Crowd view' }).click();
  await expect(page.locator('#crowd-status')).toContainText('16 recorded drops', {
    timeout: CROWD_BUILD_TIMEOUT_MS,
  });
  await page.getByRole('link', { name: 'Training viewer' }).click();
  await expect(page.locator('#viewer-status')).toContainText('8 checkpoints', {
    timeout: CROWD_BUILD_TIMEOUT_MS,
  });
  expect(failed).toEqual([]);
});

test.describe('375x812 phone', () => {
  test.use({
    viewport: { width: 375, height: 812 },
    hasTouch: true,
    isMobile: true,
    deviceScaleFactor: 1,
  });

  test('one stage at a time, large, with nothing over it', async ({ page }) => {
    test.setTimeout(2 * CROWD_BUILD_TIMEOUT_MS);
    await page.goto('/viewer.html');
    await waitForCars(page);

    // The viewer lowers its resolution on a slow machine; the canvas must keep its box.
    for (const name of ['Flat drop', 'On its side', 'Obstacles', 'Course', 'Flip plate']) {
      await page.getByRole('button', { name, exact: true }).tap();
      await expect(page.locator('.panel-title:visible')).toHaveCount(1);
      await expect(page.locator('.panel-title:visible')).toContainText(name);
      await expectNote(page, name);
      await expect(page.locator('#viewer-crashed')).toContainText(`Crashed, ${name}:`);
      // the title is text here, not a button that does nothing
      await expect(page.locator('button.panel-title')).toHaveCount(0);
      expect(await coveringTheCanvas(page), `over the cars on ${name}`).toEqual([]);
    }
    await expect(page.getByRole('button', { name: 'All stages' })).toBeHidden();

    const canvas = await page.locator('#viewer canvas').boundingBox();
    expect(canvas?.width).toBe(375);
    expect(canvas?.height ?? 0).toBeGreaterThan(300);

    for (const target of await page.locator('button:visible, a:visible').all()) {
      const box = await target.boundingBox();
      expect(box?.height ?? 0, await target.innerText()).toBeGreaterThanOrEqual(
        MIN_TOUCH_TARGET_PX,
      );
    }
    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
  });
});

for (const size of [
  { width: 1280, height: 800 },
  { width: 1440, height: 900 },
  { width: 768, height: 1024 },
]) {
  test.describe(`${size.width}x${size.height} all stages`, () => {
    test.use({ viewport: size });

    test('the cars fill their views', async ({ page }) => {
      test.setTimeout(2 * CROWD_BUILD_TIMEOUT_MS);
      await page.goto('/viewer.html');
      await waitForCars(page);
      // The drop grids span most of the view. The others start bunched, spread out and finish
      // at their own times, so each has to fill at least half of one side at some moment.
      const filled = new Set<string>();
      await expect
        .poll(
          async () => {
            for (const { arena, share } of await readStages(page)) {
              const needed = arena === 'flat' || arena === 'side' ? 0.8 : 0.5;
              if (Math.max(share.width, share.height) >= needed) {
                filled.add(arena);
              }
            }
            return filled.size;
          },
          { timeout: CROWD_BUILD_TIMEOUT_MS, intervals: [250] },
        )
        .toBe(5);
    });
  });
}

test('no text is under 13 px and there are at most five sizes', async ({ page }) => {
  test.setTimeout(2 * CROWD_BUILD_TIMEOUT_MS);
  await page.goto('/viewer.html');
  await expect(page.locator('#results svg')).toBeVisible({ timeout: CROWD_BUILD_TIMEOUT_MS });
  const sizes = await page.evaluate(() => {
    const found = new Set<number>();
    for (const element of document.querySelectorAll<HTMLElement>('body *')) {
      const ownText = [...element.childNodes].some(
        (node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim(),
      );
      if (ownText && element.getClientRects().length > 0) {
        found.add(Number.parseFloat(getComputedStyle(element).fontSize));
      }
    }
    return [...found];
  });
  expect(Math.min(...sizes)).toBeGreaterThanOrEqual(MIN_FONT_PX);
  expect(sizes.length).toBeLessThanOrEqual(5);
});

test('crashes are written out, and titles turn into buttons on a wider window', async ({
  page,
}) => {
  test.setTimeout(2 * CROWD_BUILD_TIMEOUT_MS);
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto('/viewer.html');
  await waitForCars(page);
  await expect(page.locator('button.panel-title')).toHaveCount(0);
  await page.setViewportSize({ width: 1280, height: 800 });
  await expect(page.locator('button.panel-title')).toHaveCount(5);
  await expect(page.locator('#viewer-crashed')).toContainText('Crashed, all stages:');
  await expect(page.locator('#viewer-board td').first()).toContainText(/crashed|none finished/);
});

test('keyboard focus is visible on the stage buttons', async ({ page }) => {
  await page.goto('/viewer.html');
  const button = page.getByRole('button', { name: 'Flat drop', exact: true });
  await expect(button).toBeVisible({ timeout: CROWD_BUILD_TIMEOUT_MS });
  await page.getByRole('button', { name: 'All stages' }).focus();
  await page.keyboard.press('ArrowRight');
  await expect(button).toBeFocused();
  await expect(button).toHaveCSS('outline-style', 'solid');
});

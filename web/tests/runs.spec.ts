// The Runs page (web/runs.html): it opens on a changed run, every view shows the clock's
// step, and it works by keyboard, when files fail, in light and dark and on narrow screens.
import { readFileSync } from 'node:fs';

import { expect, test, type Page } from '@playwright/test';

import { collectConsoleErrors } from './console-errors.ts';

const data = (path: string) =>
  JSON.parse(readFileSync(new URL(`../public/runs/${path}`, import.meta.url), 'utf8'));
const index = data('index.json');

/** The recording is on screen: the clock reads a step and the 3D view has drawn. */
async function opened(page: Page, url = '/runs.html'): Promise<void> {
  await page.goto(url);
  await expect(page.locator('#message')).toBeHidden();
  await expect(page.locator('#scene')).toHaveAttribute('data-step', /\d+/);
}

async function clockStep(page: Page): Promise<number> {
  const text = await page.locator('#clock').textContent();
  return Number(/step (\d+) of/.exec(text ?? '')?.[1]);
}

/** The 3D view, the plots, the events and the clock all say the same step. */
async function expectOneMoment(page: Page): Promise<number> {
  const step = await clockStep(page);
  await expect(page.locator('#scene')).toHaveAttribute('data-step', String(step));
  await expect(page.locator('#plot')).toHaveAttribute('data-step', String(step));
  const events = await page
    .locator('#moments button')
    .evaluateAll((buttons) =>
      buttons.map((button) => [
        Number((button as HTMLElement).dataset.step),
        button.getAttribute('aria-current') === 'true',
      ]),
    );
  const passed = events.filter(([at]) => (at as number) <= step).length;
  expect(events.map(([, current]) => current)).toEqual(events.map((_, i) => i === passed - 1));
  return step;
}

const seedOf = async (page: Page) =>
  Number(new URLSearchParams(new URL(page.url()).hash.slice(1)).get('seed'));

test('it opens on the changed runs and plays the first', async ({ page }) => {
  const errors = collectConsoleErrors(page);
  await opened(page);
  await expect(page.locator('#show')).toHaveValue('changed');
  await expect(page.locator('#what')).toContainText('MuJoCo recordings');
  const first = await page.locator('#body tr').first().getAttribute('data-seed');
  expect(await seedOf(page)).toBe(Number(first));
  await expect(page.locator('#count')).toContainText('59 runs');
  await expect(page.locator('#starts tr', { hasText: 'All' })).toContainText('729 (72.9%)');
  await expect(page.locator('#starts tr', { hasText: 'All' })).toContainText('719 (71.9%)');

  const before = await clockStep(page);
  await page.click('#play');
  await expect.poll(() => clockStep(page)).toBeGreaterThan(before);
  await page.click('#play');
  await expectOneMoment(page);
  expect(errors).toEqual([]);
});

test('a seek, an event jump and a plot drag move every view together', async ({ page }) => {
  await opened(page);
  await page.click('#forward');
  await expectOneMoment(page);

  const event = page.locator('#moments button').last();
  await event.click();
  expect(await expectOneMoment(page)).toBe(Number(await event.getAttribute('data-step')));

  const box = (await page.locator('#plot').boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.3, box.y + box.height / 2);
  await page.mouse.down();
  const low = await clockStep(page);
  await page.mouse.move(box.x + box.width * 0.6, box.y + box.height / 2, { steps: 5 });
  await page.mouse.up();
  expect(await expectOneMoment(page)).toBeGreaterThan(low);

  await page.selectOption('#rate', '0.1');
  await page.click('#play');
  await page.click('#play');
  await expectOneMoment(page);
});

test('J, K, the arrows, Space and Tab work', async ({ page }) => {
  await opened(page);
  const first = await seedOf(page);
  await page.keyboard.press('j');
  await expect.poll(() => seedOf(page)).not.toBe(first);
  await page.keyboard.press('k');
  await expect.poll(() => seedOf(page)).toBe(first);
  await expect(page.locator('#message')).toBeHidden();

  const start = await clockStep(page);
  await page.keyboard.press('ArrowRight');
  expect(await clockStep(page)).toBe(start + 1);
  await page.keyboard.press('ArrowLeft');
  expect(await clockStep(page)).toBe(start);

  await page.keyboard.press('Space');
  await expect(page.locator('#play')).toHaveText('Pause');
  await page.keyboard.press('Space');
  await expect(page.locator('#play')).toHaveText('Play');

  // Tab reaches a run's link, and Enter opens it.
  const link = page.locator('#body a').nth(2);
  await page.locator('#body a').nth(1).focus();
  await page.keyboard.press('Tab');
  await expect(link).toBeFocused();
  await page.keyboard.press('Enter');
  await expect.poll(() => seedOf(page)).toBe(Number(await link.textContent()));
});

test('a link names the evals and the seed', async ({ page }) => {
  const seed = index.recorded_seeds[3];
  await opened(page, `/runs.html#a=hybrid-pd-ai&b=pd&seed=${seed}`);
  await expect(page.locator('#base')).toHaveValue('hybrid-pd-ai');
  await expect(page.locator('#other')).toHaveValue('pd');
  await expect(page.locator('#info')).toContainText(`Seed ${seed}`);

  await page.selectOption('#other', 'hybrid-pd-ai');
  await expect(page.locator('#base')).toHaveValue('pd');
  await expect(page).toHaveURL(new RegExp(`a=pd&b=hybrid-pd-ai&seed=${seed}`));
});

test('a seed without a recording says so', async ({ page }) => {
  const report = data('evals/pd.json');
  const seed = report.episodes.find(
    (row: { seed: number }) => !index.recorded_seeds.includes(row.seed),
  ).seed;
  await page.goto(`/runs.html#a=pd&b=hybrid-pd-ai&seed=${seed}`);
  await expect(page.locator('#message')).toContainText(`No recording for seed ${seed}`);
  await expect(page.locator('#clock')).toBeEmpty();
});

test('a recording that fails to load says so', async ({ page }) => {
  await page.route('**/runs/runs/**', (route) => route.fulfill({ status: 500 }));
  await page.goto('/runs.html');
  await expect(page.locator('#message')).toContainText('could not be loaded (500)');
});

test('a late reply for a seed no longer chosen is dropped', async ({ page }) => {
  await opened(page);
  const [slow, wanted] = index.recorded_seeds.slice(-2);
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  await page.route(`**/runs/runs/**/seed_${slow}.json`, async (route) => {
    await held;
    await route.continue().catch(() => {});
  });
  await page.evaluate((s) => (location.hash = `a=pd&b=hybrid-pd-ai&seed=${s}`), slow);
  await expect(page.locator('#message')).toContainText('Loading recording');
  await page.evaluate((s) => (location.hash = `a=pd&b=hybrid-pd-ai&seed=${s}`), wanted);
  await expect(page.locator('#message')).toBeHidden();
  release();
  await expect(page.locator('#info')).toContainText(`Seed ${wanted}`);
  await expectOneMoment(page);
});

test('a third eval can be chosen', async ({ page }) => {
  const report = data('evals/pd.json');
  await page.route('**/runs/index.json', (route) =>
    route.fulfill({
      json: {
        ...index,
        evals: [...index.evals, { id: 'third', label: 'Third', controller: 'pd' }],
      },
    }),
  );
  await page.route('**/runs/evals/third.json', (route) => route.fulfill({ json: report }));
  await opened(page);
  await page.selectOption('#other', 'third');
  await expect(page.locator('#count')).toContainText('No runs match');
  await expect(page.locator('#message')).toContainText('No run changed');
  await expect(page.locator('#starts')).toContainText('Third');
});

test('without WebGL the plots still work', async ({ page }) => {
  await page.addInitScript(() => {
    const real = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function (this: HTMLCanvasElement, kind: string) {
      return kind.startsWith('webgl') ? null : real.call(this, kind as '2d');
    } as typeof real;
  });
  await page.goto('/runs.html');
  await expect(page.locator('#message')).toContainText('The plots still work');
  await expect(page.getByRole('button', { name: 'Car model' })).toBeDisabled();
  await expect(page.locator('#plot')).toHaveAttribute('data-step', /\d+/);
  await page.keyboard.press('ArrowRight');
  await expect(page.locator('#plot')).toHaveAttribute('data-step', String(await clockStep(page)));
});

test('the game links to the runs page', async ({ page }) => {
  await page.goto('/');
  await page.click('#title-buttons >> text=Compare test runs');
  await expect(page).toHaveURL(/runs\.html/);
});

for (const scheme of ['light', 'dark'] as const) {
  for (const width of [390, 720, 1440]) {
    test(`it fits ${width} px in ${scheme}`, async ({ page }, info) => {
      const errors = collectConsoleErrors(page);
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width, height: 900 });
      await opened(page);
      await page.click('[data-option="forces"]');
      await page.locator('#moments button').nth(1).click();
      await expectOneMoment(page);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      );
      expect(overflow).toBe(0);
      await page.screenshot({
        path: info.outputPath(`runs-${width}-${scheme}.png`),
        fullPage: true,
      });
      expect(errors).toEqual([]);
    });
  }
}

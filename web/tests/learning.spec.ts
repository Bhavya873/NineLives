// The learning section of the pause menu: by keyboard, touch and gamepad, with the learner's
// state injected through the test hook and the /api routes mocked.
import { expect, test, type Page } from '@playwright/test';

interface Hook {
  addCrash(moment: { id: string; json: string }): Promise<void>;
  showPractice(practice: object): void;
  connectLearner(learner: { reset(): void; forgetCrashes(): void }): void;
}
type HookWindow = Window & {
  ninelivesDebug?: { learning?: Hook };
  learnerCalls?: string[];
  padButtons?: number[];
};

const PRACTISED = {
  kind: 'on',
  running: false,
  practised: 12,
  policyChanged: true,
  test: { cases: 8, savesBefore: 3, savesAfter: 5 },
};

/** Mocks the server. Returns the bodies posted to it. `there` false answers like a static host. */
async function mockServer(page: Page, there: boolean): Promise<string[]> {
  const posted: string[] = [];
  await page.route('**/api/health', (route) =>
    there
      ? route.fulfill({ body: 'ok' })
      : route.fulfill({ contentType: 'text/html', body: '<p>' }),
  );
  await page.route('**/api/moments', (route) => {
    posted.push(route.request().postData() ?? '');
    return route.fulfill({ status: 201 });
  });
  return posted;
}

async function openGame(page: Page): Promise<void> {
  await page.goto('/?play=1&testhooks=1');
  await page.waitForFunction(() => (window as HookWindow).ninelivesDebug?.learning);
}

async function crash(page: Page, id: string): Promise<void> {
  await page.evaluate(
    (moment) => (window as HookWindow).ninelivesDebug?.learning?.addCrash(moment),
    { id, json: `{"id":"${id}"}` },
  );
}

async function practise(page: Page, practice: object = PRACTISED): Promise<void> {
  await page.evaluate((state) => {
    const hook = (window as HookWindow).ninelivesDebug?.learning;
    const calls: string[] = [];
    (window as HookWindow).learnerCalls = calls;
    hook?.connectLearner({
      reset: () => calls.push('reset'),
      forgetCrashes: () => calls.push('forget'),
    });
    hook?.showPractice(state);
  }, practice);
}

const learnerCalls = (page: Page) => page.evaluate(() => (window as HookWindow).learnerCalls);

test('an empty menu: nothing to delete, no practice, no sharing without a server', async ({
  page,
}) => {
  await mockServer(page, false);
  await openGame(page);
  await page.keyboard.press('Escape');

  await expect(page.locator('#learning-count')).toHaveText('No crashes saved yet');
  await expect(page.getByRole('button', { name: 'Delete saved crashes' })).toBeDisabled();
  await expect(page.locator('#learning-practice')).toBeHidden();
  await expect(page.getByRole('button', { name: 'Reset the AI' })).toBeHidden();
  await expect(page.getByRole('switch')).toBeHidden();
});

test('practice shows the saves before and after, or that nothing improved', async ({ page }) => {
  await mockServer(page, false);
  await openGame(page);
  await page.keyboard.press('Escape');

  await practise(page);
  await expect(page.locator('#learning-status')).toHaveText('AI practised on 12 crashes');
  await expect(page.locator('#learning-before')).toHaveText('3 of 8');
  await expect(page.locator('#learning-after')).toHaveText('5 of 8');
  await expect(page.locator('#learning-verdict')).toHaveText('2 more than before');

  await practise(page, {
    ...PRACTISED,
    policyChanged: false,
    test: { cases: 8, savesBefore: 3, savesAfter: 3 },
  });
  await expect(page.locator('#learning-verdict')).toHaveText('No improvement yet');
  await expect(page.getByRole('button', { name: 'Reset the AI' })).toBeDisabled();
});

test('by keyboard: reset and delete each ask first, and Esc backs out', async ({ page }) => {
  await mockServer(page, false);
  await openGame(page);
  await crash(page, 'a');
  await page.keyboard.press('Escape');
  await practise(page);
  await expect(page.locator('#learning-count')).toHaveText('1 crash saved');

  const reset = page.getByRole('button', { name: 'Reset the AI' });
  await reset.focus();
  await page.keyboard.press('Space');
  await expect(page.getByRole('button', { name: 'Keep it' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(page.locator('#learning-confirm')).toBeHidden();
  await expect(page.locator('#paused')).toBeVisible();
  await expect(reset).toBeFocused();
  expect(await learnerCalls(page)).toEqual([]);

  await page.keyboard.press('Enter');
  await page.keyboard.press('Shift+Tab');
  await expect(page.getByRole('button', { name: 'Reset', exact: true })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(page.locator('#learning-notice')).toHaveText('Original AI is back.');
  expect(await learnerCalls(page)).toEqual(['reset']);

  await page.getByRole('button', { name: 'Delete saved crashes' }).click();
  await page.getByRole('button', { name: 'Delete', exact: true }).click();
  await expect(page.locator('#learning-count')).toHaveText('No crashes saved yet');
  expect(await learnerCalls(page)).toEqual(['reset', 'forget']);
});

test('sharing is off until switched on, is remembered, and sends new crashes', async ({ page }) => {
  const posted = await mockServer(page, true);
  await openGame(page);
  await crash(page, 'before');
  await page.keyboard.press('Escape');
  const share = page.getByRole('switch', { name: 'Share new crashes' });
  await expect(share).toHaveAttribute('aria-checked', 'false');
  await expect(page.locator('#learning-sentence')).toContainText('Sends each new crash');
  expect(posted).toEqual([]);

  await share.click();
  await expect(share).toHaveAttribute('aria-checked', 'true');
  await crash(page, 'after');
  await expect.poll(() => posted).toEqual(['{"id":"after"}']);

  await openGame(page);
  await page.keyboard.press('Escape');
  await expect(share).toHaveAttribute('aria-checked', 'true');
  await share.click();
  await crash(page, 'later');
  expect(posted).toHaveLength(1);
});

test('the menu fits narrow, short and wide windows without sideways scrolling', async ({
  page,
}) => {
  await mockServer(page, true);
  await openGame(page);
  await page.keyboard.press('Escape');
  await practise(page);
  await expect(page.getByRole('switch')).toBeVisible();
  for (const [width, height] of [
    [375, 812],
    [812, 375],
    [1280, 800],
  ] as const) {
    await page.setViewportSize({ width, height });
    const box = await page.locator('#paused').evaluate((panel) => {
      const { left, right, top, bottom } = panel.getBoundingClientRect();
      return { left, right, top, bottom, overflow: panel.scrollWidth - panel.clientWidth };
    });
    expect(box.left).toBeGreaterThanOrEqual(0);
    expect(box.right).toBeLessThanOrEqual(width);
    expect(box.top).toBeGreaterThanOrEqual(0);
    expect(box.bottom).toBeLessThanOrEqual(height);
    expect(box.overflow).toBe(0);
  }
});

test.describe('on a phone', () => {
  test.use({ viewport: { width: 812, height: 375 }, hasTouch: true, isMobile: true });

  test('by touch: the switch and delete work from the pause button', async ({ page }) => {
    await mockServer(page, true);
    await openGame(page);
    await crash(page, 'a');
    await page.locator('#touch-pause').tap();

    const share = page.getByRole('switch');
    await share.tap();
    await expect(share).toHaveAttribute('aria-checked', 'true');
    await page.getByRole('button', { name: 'Delete saved crashes' }).tap();
    await page.getByRole('button', { name: 'Delete', exact: true }).tap();
    await expect(page.locator('#learning-count')).toHaveText('No crashes saved yet');
  });
});

test('by gamepad: the pad moves through the menu, asks, and backs out', async ({ page }) => {
  await page.addInitScript(() => {
    (window as HookWindow).padButtons = [];
    navigator.getGamepads = () => {
      const down = (window as HookWindow).padButtons ?? [];
      const buttons = Array.from({ length: 17 }, (_, index) => ({
        pressed: down.includes(index),
        touched: false,
        value: down.includes(index) ? 1 : 0,
      }));
      return [{ connected: true, mapping: 'standard', axes: [0, 0], buttons } as never];
    };
  });
  await mockServer(page, false);
  await openGame(page);
  await crash(page, 'a');

  /** Holds a button for two frames, then lets go for two. */
  const press = async (button: number) => {
    for (const held of [[button], []]) {
      await page.evaluate(async (buttons) => {
        (window as HookWindow).padButtons = buttons;
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
      }, held);
    }
  };
  const [a, b, start, up, down] = [0, 1, 9, 12, 13];
  await press(start);
  await expect(page.locator('#paused')).toBeVisible();

  await press(up);
  await expect(page.getByRole('button', { name: 'Delete saved crashes' })).toBeFocused();
  await press(a);
  await expect(page.getByRole('button', { name: 'Keep them' })).toBeFocused();
  await press(b);
  await expect(page.locator('#learning-confirm')).toBeHidden();
  await press(a);
  await press(up);
  await press(a);
  await expect(page.locator('#learning-count')).toHaveText('No crashes saved yet');

  await press(down);
  await press(b);
  await expect(page.locator('#paused')).toBeHidden();
});

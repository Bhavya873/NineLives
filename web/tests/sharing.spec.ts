// The sharing switch in the pause menu and real crashes, with the /api routes intercepted.
import { expect, test, type Page } from '@playwright/test';

type TestWindow = Window & {
  ninelivesDebug?: { heartsLeft(): number; started(): boolean };
  padButtons?: number[];
};

/** Drop-test seeds that PD cannot save on the playground, with the height in m at which each
 * one's moment starts, so a posted body says which crash it came from. Checked flown in this
 * order: not every seed that crashes on its own also crashes after another drop. */
const CRASHES = {
  first: { seed: 8, heightM: 1.6 },
  second: { seed: 12, heightM: 2.1 },
  third: { seed: 28, heightM: 3.0 },
  fourth: { seed: 47, heightM: 7.7 },
};
/** Generous limit for slow CI machines. */
const SLOW_MACHINE_TIMEOUT_MS = 60_000;

/** Intercepts the server. Returns the bodies posted. `there` false answers like a static host. */
async function mockServer(page: Page, there: boolean): Promise<string[]> {
  const posted: string[] = [];
  await page
    .context()
    .route('**/api/health', (route) =>
      route.fulfill(there ? { body: 'ok' } : { status: 404, body: 'not found' }),
    );
  await page.context().route('**/api/moments', (route) => {
    posted.push(route.request().postData() ?? '');
    return route.fulfill({ status: 201 });
  });
  return posted;
}

/** Opens the running game on PD alone, so the drop test can end in a crash. */
async function openGame(page: Page): Promise<void> {
  await page.goto('/?play=1&controller=pd');
  await page.waitForFunction(() => (window as TestWindow).ninelivesDebug?.started(), null, {
    timeout: SLOW_MACHINE_TIMEOUT_MS,
  });
}

const hearts = (page: Page) =>
  page.evaluate(() => (window as TestWindow).ninelivesDebug?.heartsLeft() ?? 0);

/** A real crash: the X drop test from `seed`, played until it costs a life. */
async function crash(page: Page, { seed }: { seed: number }): Promise<void> {
  const before = await hearts(page);
  await page.evaluate((value) => {
    Math.random = () => value / 2 ** 32;
  }, seed);
  await page.keyboard.press('KeyX');
  await expect.poll(() => hearts(page), { timeout: SLOW_MACHINE_TIMEOUT_MS }).toBe(before - 1);
}

const shareSwitch = (page: Page) => page.getByRole('switch', { name: 'Share new crashes' });

async function toggleInMenu(page: Page): Promise<void> {
  await page.keyboard.press('Escape');
  await shareSwitch(page).click();
  await page.keyboard.press('Escape');
}

test('nothing is sent with sharing off; on, each crash posts its moment', async ({ page }) => {
  // Four drops flown in real time.
  test.setTimeout(3 * SLOW_MACHINE_TIMEOUT_MS);
  const posted = await mockServer(page, true);
  const heights = () => posted.map((body) => Math.round(JSON.parse(body).position_m[1] * 10) / 10);
  await openGame(page);
  await crash(page, CRASHES.first);
  await toggleInMenu(page);
  await crash(page, CRASHES.second);

  await expect.poll(heights).toEqual([CRASHES.second.heightM]);
  // The wasm build's own check: it throws on anything but one valid moment.
  const wasm = '../tests-node/load-wasm.mjs';
  const { momentId } = (await import(wasm)) as { momentId: (json: string) => string };
  expect(momentId(posted[0] as string)).toMatch(/^[0-9a-f]{16}$/);

  await toggleInMenu(page);
  await crash(page, CRASHES.third);
  await toggleInMenu(page);
  await crash(page, CRASHES.fourth);
  await expect.poll(heights).toEqual([CRASHES.second.heightM, CRASHES.fourth.heightM]);
});

test('with no server and sharing off the pause menu has no sharing section', async ({ page }) => {
  await mockServer(page, false);
  await openGame(page);
  const health = page.waitForResponse('**/api/health');
  await page.keyboard.press('Escape');
  await health;
  await expect(page.locator('#sharing')).toBeHidden();
});

test('the switch is described by the consent sentence and the choice is kept', async ({ page }) => {
  await mockServer(page, true);
  await openGame(page);
  await page.keyboard.press('Escape');
  await expect(shareSwitch(page)).toHaveAttribute('aria-checked', 'false');
  await expect(shareSwitch(page)).toHaveAccessibleDescription(
    /^Sends each new crash to help train the AI: /,
  );

  // Space presses it: the driving keys do not swallow it.
  await shareSwitch(page).focus();
  await page.keyboard.press('Space');
  await openGame(page);
  await page.keyboard.press('Escape');
  await expect(shareSwitch(page)).toHaveAttribute('aria-checked', 'true');
});

test('sharing on with no server still shows the switch, to turn it off', async ({ page }) => {
  await mockServer(page, false);
  await page.addInitScript(() => localStorage.setItem('ninelives.share', 'on'));
  await openGame(page);
  await page.keyboard.press('Escape');

  await shareSwitch(page).click();

  await expect(page.locator('#sharing')).toBeHidden();
  await expect(page.locator('#paused')).toBeFocused();
});

test('turning sharing off in one tab turns it off in the other', async ({ page }) => {
  await mockServer(page, true);
  await openGame(page);
  await page.keyboard.press('Escape');
  await shareSwitch(page).click();
  const other = await page.context().newPage();
  await openGame(other);
  await other.keyboard.press('Escape');

  await shareSwitch(other).click();

  await expect(shareSwitch(page)).toHaveAttribute('aria-checked', 'false');
});

test('the menu fits narrow, short and wide windows without scrolling', async ({ page }) => {
  await mockServer(page, true);
  await openGame(page);
  await page.keyboard.press('Escape');
  await expect(shareSwitch(page)).toBeVisible();
  for (const [width, height] of [
    [375, 812],
    [812, 375],
    [1280, 800],
  ] as const) {
    await page.setViewportSize({ width, height });
    const overflow = await page.locator('#paused').evaluate((panel) => {
      const box = panel.getBoundingClientRect();
      const outside = box.left < 0 || box.top < 0 || box.right > innerWidth;
      return [outside || box.bottom > innerHeight, panel.scrollHeight - panel.clientHeight];
    });
    expect(overflow).toEqual([false, 0]);
  }
});

test.describe('on a phone', () => {
  test.use({ viewport: { width: 812, height: 375 }, hasTouch: true, isMobile: true });

  test('a tap on the switch turns sharing on', async ({ page }) => {
    await mockServer(page, true);
    await openGame(page);
    await page.locator('#touch-pause').tap();

    await shareSwitch(page).tap();

    await expect(shareSwitch(page)).toHaveAttribute('aria-checked', 'true');
  });
});

test('by gamepad: the first A does nothing, then the pad reaches the switch', async ({ page }) => {
  await page.addInitScript(() => {
    (window as TestWindow).padButtons = [];
    navigator.getGamepads = () => {
      const down = (window as TestWindow).padButtons ?? [];
      const buttons = Array.from({ length: 17 }, (_, index) => ({
        pressed: down.includes(index),
        touched: false,
        value: down.includes(index) ? 1 : 0,
      }));
      return [{ connected: true, mapping: 'standard', axes: [0, 0], buttons } as never];
    };
  });
  await mockServer(page, true);
  await openGame(page);

  /** Holds a button for two frames, then lets go for two. */
  const press = async (button: number) => {
    for (const held of [[button], []]) {
      await page.evaluate(async (buttons) => {
        (window as TestWindow).padButtons = buttons;
        await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
      }, held);
    }
  };
  const [a, b, start, up] = [0, 1, 9, 12];
  await press(start);
  await expect(page.locator('#paused')).toBeFocused();
  await expect(shareSwitch(page)).toBeVisible();

  await press(a);
  await expect(page.locator('#paused')).toBeVisible();
  expect(page.url()).not.toContain('viewer');

  await press(up);
  await expect(shareSwitch(page)).toBeFocused();
  await press(a);
  await expect(shareSwitch(page)).toHaveAttribute('aria-checked', 'true');
  await press(b);
  await expect(page.locator('#paused')).toBeHidden();
});

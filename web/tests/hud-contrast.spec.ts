// HUD text must read at 4.5:1 whatever the scene behind it. Each group of panels is shown over
// pure white and pure black, which bound every colour the scene can put there; the text is then
// hidden and the pixels it covered are read back from a screenshot.
import { expect, test, type Page } from '@playwright/test';

const SCENES = ['#ffffff', '#000000'];
const MIN_RATIO = 4.5;
/** The wordmark and the solid rust buttons are large text over no scene colour of their own. */
const MIN_RATIO_LARGE = 3;
const LARGE_TEXT = '.wordmark, button.primary';

interface TextBox {
  name: string;
  colour: string;
  isLarge: boolean;
  rects: { x: number; y: number; width: number; height: number }[];
}

/** Loads the game, then stops its frame loop so it no longer rewrites the HUD. */
async function openStillGame(page: Page): Promise<void> {
  await page.goto('/?play=1');
  await page.waitForFunction(() => 'ninelivesDebug' in window);
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => {
        window.requestAnimationFrame = () => 0;
        setTimeout(resolve, 200);
      }),
  );
}

/** Every visible piece of text under `roots`: where it is and what colour it is. */
async function readTexts(page: Page, roots: string): Promise<TextBox[]> {
  return page.evaluate(
    ({ selector, large }) => {
      const boxes: TextBox[] = [];
      for (const root of document.querySelectorAll(selector)) {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        while (walker.nextNode()) {
          const node = walker.currentNode;
          const parent = node.parentElement!;
          if (!node.textContent?.trim() || !parent.checkVisibility()) {
            continue;
          }
          const range = document.createRange();
          range.selectNodeContents(node);
          boxes.push({
            name: node.textContent.trim(),
            colour: getComputedStyle(parent).color,
            isLarge: parent.closest(large) !== null,
            rects: Array.from(range.getClientRects(), (r) => r.toJSON() as DOMRect),
          });
        }
      }
      return boxes;
    },
    { selector: roots, large: LARGE_TEXT },
  );
}

/** The lowest contrast of each text against any pixel of `screenshot` it covers. */
async function lowestRatios(page: Page, screenshot: Buffer, texts: TextBox[]): Promise<number[]> {
  return page.evaluate(
    async ({ png, boxes }) => {
      const image = new Image();
      image.src = `data:image/png;base64,${png}`;
      await image.decode();
      const canvas = document.createElement('canvas');
      canvas.width = image.width;
      canvas.height = image.height;
      const context = canvas.getContext('2d', { willReadFrequently: true })!;
      context.drawImage(image, 0, 0);

      const linear = (level: number) =>
        level / 255 <= 0.04045 ? level / 255 / 12.92 : ((level / 255 + 0.055) / 1.055) ** 2.4;
      const luminance = ([r = 0, g = 0, b = 0]: ArrayLike<number> & Iterable<number>) =>
        0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);

      return boxes.map((box) => {
        const text = luminance(box.colour.match(/[\d.]+/g)!.map(Number));
        let lowest = Infinity;
        for (const { x, y, width, height } of box.rects) {
          const { data } = context.getImageData(x, y, Math.ceil(width), Math.ceil(height));
          for (let at = 0; at < data.length; at += 4) {
            const behind = luminance(data.subarray(at, at + 3));
            const ratio = (Math.max(text, behind) + 0.05) / (Math.min(text, behind) + 0.05);
            lowest = Math.min(lowest, ratio);
          }
        }
        return lowest;
      });
    },
    { png: screenshot.toString('base64'), boxes: texts },
  );
}

/** Fails unless every text under `roots` reads over both the white and the black scene. */
async function expectReadable(page: Page, roots: string, mustInclude: string[]): Promise<void> {
  for (const scene of SCENES) {
    const sceneStyle = await page.addStyleTag({
      content: `#game { visibility: hidden } html, body { background: ${scene} !important }`,
    });
    const texts = await readTexts(page, roots);
    expect(texts.map((text) => text.name)).toEqual(expect.arrayContaining(mustInclude));
    const hideText = await page.addStyleTag({
      content: '* { color: transparent !important; text-shadow: none !important }',
    });
    const ratios = await lowestRatios(
      page,
      await page.screenshot({ animations: 'disabled' }),
      texts,
    );
    const unreadable = texts
      .map((text, index) => ({ text, ratio: ratios[index]! }))
      .filter(({ text, ratio }) => !(ratio >= (text.isLarge ? MIN_RATIO_LARGE : MIN_RATIO)))
      .map(({ text, ratio }) => `"${text.name}" ${ratio.toFixed(2)}:1 over ${scene}`);
    expect(unreadable).toEqual([]);
    await hideText.evaluate((style) => (style as Element).remove());
    await sceneStyle.evaluate((style) => (style as Element).remove());
  }
}

/** Fills and unhides every driving readout, with the key card open. */
async function showDrivingHud(page: Page, toast: { text: string; tone: string }): Promise<void> {
  await page.evaluate(({ text, tone }) => {
    const show = (id: string, content?: string) => {
      const element = document.getElementById(id)!;
      element.hidden = false;
      if (content !== undefined) {
        element.textContent = content;
      }
      return element;
    };
    document.documentElement.dataset['gamepad'] = 'on';
    document.getElementById('hud-keys')!.dataset['collapsed'] = 'false';
    show('hud-toast', text).dataset['tone'] = tone;
    show('hud-too-slow', 'need 216 km/h');
    show('hud-hint', 'wheels down first');
    show('hud-envelope');
    // These two fade by opacity as well as hiding.
    show('hud-nozzle-tile').style.opacity = '1';
    show('hud-g-tile').style.opacity = '1';
    show('hud-perf', '60 fps  1.2 ms');
    show('hud-speed-value', '250');
    document.getElementById('hud-speed')!.classList.add('fast');
  }, toast);
}

const DRIVING_HUD =
  '#hud-top-left, #hud-messages, #hud-top-right, #hud-dash, #hud-nozzle-tile, #hud-g-tile, ' +
  '#hud-mode, #hud-wind, #hud-perf';

test('the driving HUD reads over any scene, with a red toast and fast speed', async ({ page }) => {
  await openStillGame(page);

  await showDrivingHud(page, { text: 'crashed: on its side', tone: 'danger' });
  await expectReadable(page, DRIVING_HUD, ['crashed: on its side', '250', 'drive', 'Off']);

  await showDrivingHud(page, { text: 'back in bounds', tone: '' });
  await expectReadable(page, '#hud-messages', ['back in bounds', 'need 216 km/h']);
});

for (const [panel, roots, sample] of [
  ['pause card', '#paused', 'Compare test runs'],
  ['game-over card', '#game-over', 'Source and write-up on GitHub'],
  ['title card', '#title', 'Watch the AI train'],
] as const) {
  test(`the ${panel} reads over any scene`, async ({ page }) => {
    await openStillGame(page);
    await page.evaluate((selector) => {
      document.querySelector<HTMLElement>(selector)!.hidden = false;
    }, roots);

    await expectReadable(page, roots, [sample]);
  });
}

test.describe('on a phone', () => {
  test.use({ viewport: { width: 844, height: 390 }, hasTouch: true, isMobile: true });

  test('the touch buttons read over any scene, held down too', async ({ page }) => {
    await openStillGame(page);
    const buttons = '#touch-boost, #touch-hop';
    await expectReadable(page, buttons, ['Boost', 'Hop']);

    await page.evaluate((selector) => {
      document.querySelectorAll(selector).forEach((button) => button.classList.add('pressed'));
    }, buttons);
    await expectReadable(page, buttons, ['Boost', 'Hop']);
  });
});

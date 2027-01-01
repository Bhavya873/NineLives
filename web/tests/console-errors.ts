// Shared by the Playwright tests: collects every console error a page logs, and every warning
// from three.js (something is drawn wrong, or will be after an upgrade), so a test can assert
// the page ran clean. Other warnings stay out: Chromium logs GPU warnings of its own.
import type { Page } from '@playwright/test';

/** Collects the text of every console error and three.js warning the page logs from now on. */
export function collectConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on('console', (message) => {
    const isThreeWarning = message.type() === 'warning' && message.text().startsWith('THREE.');
    if (message.type() === 'error' || isThreeWarning) {
      errors.push(message.text());
    }
  });
  return errors;
}

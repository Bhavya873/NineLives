// Playwright smoke tests run against the production build (`vite preview`).
// Set PLAYWRIGHT_CHROMIUM_PATH to use an already installed Chromium instead of
// the one `npx playwright install` downloads.
import { defineConfig } from '@playwright/test';

// Set PLAYWRIGHT_PREVIEW_PORT to run next to another preview server (Playwright reuses a server
// that is already on the port, so a second checkout would test the first one's build).
const PREVIEW_PORT = Number(process.env.PLAYWRIGHT_PREVIEW_PORT ?? 4173);

export default defineConfig({
  testDir: 'tests',
  // CI's runner is small, and with the debug wasm one page boot could take longer there than the
  // 30 s default; the slow viewer specs set their own, longer timeouts.
  timeout: process.env.CI ? 90_000 : 30_000,
  // CI runs one test at a time in each of its shards (scripts/e2e-shard.mjs): with 2 workers, viewer.spec.ts and viewer-landscape.spec.ts ran
  // together, so 10 stage Web Workers shared 4 cores and the landing waits timed out now and then.
  // Local runs use 2, not Playwright's default (4 on an 8-core Mac): on 2026-12-30 a full run at 2
  // passed 89 of 89 in 8.5 min, with the 1-minute load average peaking at 28.8 (docs/EXPERIMENTS.md).
  workers: process.env.CI ? 1 : 2,
  use: {
    baseURL: `http://localhost:${PREVIEW_PORT}`,
    launchOptions: {
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || undefined,
    },
  },
  webServer: {
    command: `npx vite preview --port ${PREVIEW_PORT} --strictPort`,
    url: `http://localhost:${PREVIEW_PORT}`,
    reuseExistingServer: !process.env.CI,
  },
});

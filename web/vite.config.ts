// Vite settings for the Nine Lives web game: four pages: the game, the training viewer, its crowd view and the run triage.
import { fileURLToPath } from 'node:url';

import { defineConfig } from 'vite';

export default defineConfig({
  build: {
    target: 'es2022',
    // three.js alone is about 700 kB minified; one bundle is fine for this game.
    chunkSizeWarningLimit: 1000,
    rollupOptions: {
      input: {
        game: fileURLToPath(new URL('./index.html', import.meta.url)),
        viewer: fileURLToPath(new URL('./viewer.html', import.meta.url)),
        crowd: fileURLToPath(new URL('./crowd.html', import.meta.url)),
        runs: fileURLToPath(new URL('./runs.html', import.meta.url)),
      },
    },
  },
  // Each stage of the training viewer is stepped in its own module worker.
  worker: { format: 'es' },
  server: {
    // The pages import configs/*.toml, models/policy.json and the car's URDF (assets/) from
    // the repo root. Allow only those folders (plus this one), so the dev server never
    // serves other repo files.
    fs: { allow: ['.', '../assets', '../configs', '../models'] },
  },
});

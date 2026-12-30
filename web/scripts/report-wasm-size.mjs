// Reports the gzipped size of the built wasm against the SPEC 11.7 budget (2.5 MB gzipped).
// Run after `npm run wasm:release && npm run build`. Exits 1 when over the budget.
//
// Usage: node scripts/report-wasm-size.mjs [--max-bytes N]
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { WASM_GZIP_BUDGET_BYTES } from '../src/shared/wasm-budget.ts';
import { gzippedBytes } from './gzip-size.mjs';

const flag = process.argv.indexOf('--max-bytes');
const maxBytes = flag >= 0 ? Number(process.argv[flag + 1]) : WASM_GZIP_BUDGET_BYTES;
const assetsDir = join(dirname(fileURLToPath(import.meta.url)), '..', 'dist', 'assets');

const wasmFiles = readdirSync(assetsDir).filter((name) => name.endsWith('.wasm'));
if (wasmFiles.length === 0) {
  console.error(`no .wasm in ${assetsDir}; run npm run wasm:release && npm run build first`);
  process.exit(1);
}
let failed = false;
for (const name of wasmFiles) {
  const bytes = readFileSync(join(assetsDir, name));
  const gzipped = gzippedBytes(bytes);
  const mb = (n) => (n / (1024 * 1024)).toFixed(2);
  const verdict = gzipped <= maxBytes ? 'ok' : 'OVER BUDGET';
  console.log(
    `${name}: ${mb(bytes.length)} MB raw, ${mb(gzipped)} MB gzipped (budget ${mb(maxBytes)} MB) ${verdict}`,
  );
  failed ||= gzipped > maxBytes;
}
process.exit(failed ? 1 : 0);

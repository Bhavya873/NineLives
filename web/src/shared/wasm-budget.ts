// The download budget for a wasm build (SPEC 11.7). Used by scripts/report-wasm-size.mjs
// and by the MuJoCo bench (bench/limits.ts).

/** Largest gzipped wasm file the game may ship, in bytes. */
export const WASM_GZIP_BUDGET_BYTES = 2.5 * 1024 * 1024;

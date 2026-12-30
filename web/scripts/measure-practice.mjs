// Measures how long one Practice.step() takes in wasm (a Web Worker runs it in a loop).
//
// Usage: npm run wasm:release && node scripts/measure-practice.mjs
// Run it on a release build; debug builds are many times slower. Times depend on the
// machine's load, so the load average is printed with them.
import { loadavg } from 'node:os';
import { performance } from 'node:perf_hooks';

import { Practice, crashFromADrop, newGame, policyJson } from '../tests-node/load-wasm.mjs';

// Enough for the first flights of every case (about 80 steps) and many candidates.
const STEPS = 400;
const CRASHES = 10n;

const practice = new Practice(policyJson, policyJson, 1n);
for (let crash = 0n; crash < CRASHES; crash += 1n) {
  practice.add_moment(crashFromADrop(newGame(), 100n * crash));
}

const times = [];
while (times.length < STEPS) {
  const startMs = performance.now();
  const more = practice.step();
  times.push(performance.now() - startMs);
  if (!more) break;
}

times.sort((a, b) => a - b);
const at = (share) => times[Math.min(times.length - 1, Math.floor(share * times.length))];
console.log(
  `practice step: median ${at(0.5).toFixed(1)} ms, p95 ${at(0.95).toFixed(1)} ms, ` +
    `max ${at(1).toFixed(1)} ms over ${times.length} steps (load ${loadavg()[0].toFixed(0)})`,
);
console.log(practice.progress());

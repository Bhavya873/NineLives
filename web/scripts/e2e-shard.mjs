// Runs one shard of the browser tests, for GitHub's parallel jobs:
//
//   node scripts/e2e-shard.mjs 2/8    the second of eight shards
//
// Playwright's own --shard cuts the list into runs of neighbours. More than half of the time is in
// viewer-layout.spec.ts, so one shard would get most of it. Here the slowest tests are dealt first,
// each to the shard with the least work so far. No test shares state with its neighbours.
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const webDir = join(dirname(fileURLToPath(import.meta.url)), '..');

// Seconds of one test on GitHub's runner, from the `list` lines of run 53043541371 (105 tests, 771 s
// in all). They only balance the shards: a test that is not named here runs all the same. The shards'
// logs give the times to update them with.

// The tests of 15 s or more, by the end of their line: the title, after its group where that is
// needed to tell two tests apart.
const SLOW_TESTS = {
  'all stages at 1280x800 say what is not shown': 45,
  '768x1024 all stages › the cars fill their views': 41,
  '1280x800 all stages › the cars fill their views': 41,
  '375x812 phone › one stage at a time, large, with nothing over it': 36,
  'all stages at 768x1024 say what is not shown': 26,
  'all stages at 844x390 say what is not shown': 23,
  'reduced motion stops the camera easing': 23,
  'tapping the flip key twice flies a double back flip and says so': 19,
  'nothing is sent with sharing off; on, each crash posts its moment': 19,
  'pausing while moving holds the car and camera still': 18,
  'a stage tab focuses that stage and All shows every stage again': 18,
  'clicking a panel title, a number key and Esc move the focus': 17,
  'turning sharing off in one tab turns it off in the other': 17,
  'all stages at 667x375 say what is not shown': 16,
};

// The average of each file's other tests.
const FILE_SECONDS = {
  'course.spec.ts': 2,
  'crowd-grid.spec.ts': 12,
  'hud.spec.ts': 5,
  'progress-panel.spec.ts': 6,
  'runs.spec.ts': 1,
  'sharing.spec.ts': 5,
  'smoke.spec.ts': 6,
  'touch.spec.ts': 5,
  'ui-polish.spec.ts': 5,
  'viewer-landscape.spec.ts': 3,
  'viewer-layout.spec.ts': 4,
  'viewer.spec.ts': 4,
  'watch-training.spec.ts': 6,
};
const OTHER_SECONDS = 5;

const SLOW = Object.entries(SLOW_TESTS);

function seconds({ file, line }) {
  const slow = SLOW.find(([end]) => line.endsWith(` › ${end}`));
  return slow?.[1] ?? FILE_SECONDS[file] ?? OTHER_SECONDS;
}

/** The shard number and the number of shards in a text like `2/8`. */
export function parseShard(text) {
  const [, number, count] = /^(\d+)\/(\d+)$/.exec(text ?? '')?.map(Number) ?? [];
  if (!(number >= 1 && number <= count)) {
    throw new Error(`a shard is written like 2/8, not ${text}`);
  }
  return { number, count };
}

/** Every test in Playwright's JSON report as its id, its file and its line in a `--test-list` file. */
export function listTests(report) {
  const tests = [];
  const visit = (suite, path) => {
    const [file] = path;
    for (const spec of suite.specs ?? []) {
      tests.push({ id: spec.id, file, line: [...path, spec.title].join(' › ') });
    }
    for (const child of suite.suites ?? []) {
      // A group without a title is not part of a test's path.
      visit(child, child.title ? [...path, child.title] : path);
    }
  };
  for (const file of report.suites) {
    visit(file, [file.file]);
  }
  return tests;
}

/** The tests of shard `number` (from 1) of `count`; all shards take about the same time. */
export function pickShard(tests, { number, count }) {
  const shards = Array.from({ length: count }, () => ({ time: 0, tests: [] }));
  for (const test of tests.toSorted((a, b) => seconds(b) - seconds(a))) {
    const least = shards.reduce((best, shard) => (shard.time < best.time ? shard : best));
    least.time += seconds(test);
    least.tests.push(test);
  }
  return shards[number - 1].tests;
}

function playwright(args, env = {}) {
  const options = { cwd: webDir, env: { ...process.env, ...env } };
  return spawnSync('npx', ['playwright', 'test', ...args], { ...options, stdio: 'inherit' }).status;
}

function main() {
  const shard = parseShard(process.argv[2]);
  const folder = mkdtempSync(join(tmpdir(), 'e2e-shard-'));
  try {
    const listed = (...args) => {
      const file = join(folder, 'report.json');
      const env = { PLAYWRIGHT_JSON_OUTPUT_FILE: file };
      if (playwright(['--list', '--reporter=json', ...args], env) !== 0) {
        throw new Error('Playwright could not list the tests');
      }
      return listTests(JSON.parse(readFileSync(file, 'utf8')));
    };
    const picked = pickShard(listed(), shard);
    if (picked.length === 0) {
      throw new Error(`shard ${process.argv[2]} has no tests`);
    }
    const testList = join(folder, 'tests.txt');
    writeFileSync(testList, picked.map(({ line }) => `${line}\n`).join(''));
    // A title the list cannot name would drop a test without a word, so ask what it selects.
    const ids = (tests) => JSON.stringify(tests.map(({ id }) => id).sort());
    if (ids(listed('--test-list', testList)) !== ids(picked)) {
      throw new Error('Playwright does not select exactly the tests of this shard');
    }
    // One line for each test with its time, so that the log shows which are slow.
    process.exitCode = playwright(['--test-list', testList, '--reporter=list']) ?? 1;
  } finally {
    rmSync(folder, { recursive: true });
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  main();
}

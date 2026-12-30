// The MuJoCo bench page: runs each measurement and shows it as text, so a phone can be
// read by eye. scripts/measure-mujoco-browser.mjs drives it through window.mujocoBench.
import { requireElement } from '../src/shared/dom.ts';
import { createFrameTest, type FrameResult, type FrameTest } from './draw.ts';
import { loadEngine, sceneXml, spinMs, wasmUrl } from './engine.ts';
import { framesVerdict, LIMITS, physicsVerdict, sizeVerdict } from './limits.ts';
import type { Answer, FromWorker, Request } from './protocol.ts';
import { type Car, freeCars, growFleet, type Speed, timeSpeed } from './stepping.ts';

const CAR_COUNTS = [1, 8, 64];
const TIMED_RUN = { warmUpMs: 500, runMs: 2000 };
const FRAMES = 300;
/** Longer than the frame test needs, so the car is stepped for all of it. */
const DRIVE_MS = 8000;

/** Which thread's mj_step is timed: the main thread only when a worker cannot be slowed. */
export type StepThread = 'worker' | 'main';

export interface Report {
  load_ms: number;
  memory_bytes: Record<string, number>;
  speed_thread: StepThread;
  speed: Speed[];
  frames: FrameResult & { physics_steps_per_s: number };
}

interface BenchWorker {
  ask<T extends Request['type']>(request: Extract<Request, { type: T }>): Promise<Answer<T>>;
}

function startWorker(onPose: FrameTest['show']): BenchWorker {
  const worker = new Worker(new URL('./worker.ts', import.meta.url), { type: 'module' });
  let waiting: { resolve: (value: unknown) => void; reject: (error: Error) => void } | null = null;
  let broken: Error | null = null;
  const fail = (message: string): void => {
    broken = new Error(`The bench worker failed: ${message}`);
    waiting?.reject(broken);
  };
  worker.onerror = (event) => fail(event.message || 'it could not be loaded');
  worker.onmessage = (event: MessageEvent<FromWorker>) => {
    const message = event.data;
    if (message.type === 'pose') {
      onPose(message);
    } else if (message.type === 'error') {
      fail(message.message);
    } else {
      waiting?.resolve(message.value);
    }
  };
  return {
    ask<T extends Request['type']>(request: Extract<Request, { type: T }>): Promise<Answer<T>> {
      return new Promise((resolve, reject) => {
        if (broken) {
          reject(broken);
          return;
        }
        waiting = { resolve: resolve as (value: unknown) => void, reject };
        worker.postMessage(request);
      });
    },
  };
}

function show(id: string, text: string): void {
  requireElement(id).textContent = text;
}

const mb = (bytes: number): string => `${(bytes / (1024 * 1024)).toFixed(2)} MB`;

/** Raw and gzipped bytes of the wasm file and its JS loader, as this browser gzips them. */
async function showSizes(): Promise<void> {
  const loader = await import('@mujoco/mujoco?raw');
  const response = await fetch(wasmUrl);
  if (!response.ok) {
    throw new Error(`Could not fetch ${wasmUrl}: HTTP ${response.status}`);
  }
  const files = { wasm: await response.blob(), loader: new Blob([loader.default]) };
  const lines: string[] = [];
  let total = 0;
  for (const [name, file] of Object.entries(files)) {
    const stream = file.stream().pipeThrough(new CompressionStream('gzip'));
    const gzipped = (await new Response(stream).blob()).size;
    total += gzipped;
    const verdict =
      name === 'wasm' ? ` (limit ${mb(LIMITS.gzipBytes)}: ${sizeVerdict(gzipped)})` : '';
    lines.push(`${name}: ${mb(file.size)} raw, ${mb(gzipped)} gzipped${verdict}`);
  }
  lines.push(`together: ${mb(total)} gzipped, by this browser's gzip`);
  show('size', lines.join('\n'));
}

const carsText = (count: number): string => `${count} ${count === 1 ? 'car' : 'cars'}`;

function speedText(row: Speed): string {
  return (
    `${carsText(row.cars)}: ${row.total_steps_per_s} steps/s, ${row.steps_per_s_per_car} per car ` +
    `(limit ${LIMITS.stepsPerSPerCar}: ${physicsVerdict(row.steps_per_s_per_car)})`
  );
}

async function measureFrames(worker: BenchWorker, frameTest: FrameTest): Promise<Report['frames']> {
  const driving = worker.ask<'drive'>({ type: 'drive', durationMs: DRIVE_MS });
  const [times, physics_steps_per_s] = await Promise.all([frameTest.measure(FRAMES), driving]);
  return { ...times, physics_steps_per_s };
}

/** Loads more cars count by count, showing each result as it arrives, so that a device
 * that runs out of memory still shows the smaller counts. */
async function measureFleets(
  worker: BenchWorker,
  stepOn: StepThread,
): Promise<Pick<Report, 'memory_bytes' | 'speed'>> {
  const mujoco = stepOn === 'main' ? await loadEngine() : null;
  const mainCars: Car[] = [];
  const memory_bytes: Report['memory_bytes'] = {};
  const speed: Speed[] = [];
  const memoryLines: string[] = [];
  const speedLines = [`mj_step on the ${stepOn} thread, flat ground`];
  try {
    for (const count of CAR_COUNTS) {
      const bytes = await worker.ask<'memory'>({ type: 'memory', count });
      memory_bytes[count] = bytes;
      memoryLines.push(`${carsText(count)}: ${mb(bytes)} wasm heap`);
      show('memory', memoryLines.join('\n'));
      let row: Speed;
      if (mujoco) {
        growFleet(mujoco, sceneXml, mainCars, count);
        row = timeSpeed(mujoco, mainCars, TIMED_RUN);
      } else {
        row = await worker.ask<'speed'>({ type: 'speed', count, run: TIMED_RUN });
      }
      speed.push(row);
      speedLines.push(speedText(row));
      show('speed', speedLines.join('\n'));
    }
  } finally {
    freeCars(mainCars);
  }
  return { memory_bytes, speed };
}

function showFrames(frames: Report['frames']): void {
  const { work_ms: work, interval_ms: interval } = frames;
  const times = (t: typeof work): string =>
    `mean ${t.mean}, median ${t.median}, p95 ${t.p95}, max ${t.max} ms`;
  show(
    'frames',
    [
      `${frames.frames_per_s} frames/s: ${framesVerdict(frames.frames_per_s, work.p95)}`,
      `work: ${times(work)}`,
      `interval: ${times(interval)}`,
      `physics: ${Math.round(frames.physics_steps_per_s)} steps/s while drawing`,
    ].join('\n'),
  );
}

async function run(stepOn: StepThread): Promise<Report> {
  const frameTest = createFrameTest(requireElement('view'));
  show('status', 'Loading MuJoCo…');
  const startMs = performance.now();
  const worker = startWorker(frameTest.show);
  await worker.ask<'load'>({ type: 'load' });
  const load_ms = Math.round(performance.now() - startMs);
  show('load', `${load_ms} ms from starting the worker to the first compiled car (local serving)`);
  await showSizes();

  show('status', 'Drawing…');
  const frames = await measureFrames(worker, frameTest);
  showFrames(frames);

  show('status', 'Measuring memory and speed…');
  const { memory_bytes, speed } = await measureFleets(worker, stepOn);
  show('status', 'Done.');
  return { load_ms, memory_bytes, speed_thread: stepOn, speed, frames };
}

/** How long the same arithmetic takes on each thread, to see what a CPU slowdown slows. */
async function spin(): Promise<{ main: number; worker: number }> {
  const worker = startWorker(() => {});
  return { main: spinMs(), worker: await worker.ask<'spin'>({ type: 'spin' }) };
}

function showFailure(error: unknown): never {
  show('status', `Failed: ${String(error)}`);
  throw error;
}

show('device', `${navigator.userAgent}\n${navigator.hardwareConcurrency} logical cores`);

// The measuring script asks for `?manual` and starts the run itself.
if (new URLSearchParams(location.search).has('manual')) {
  Object.assign(window, {
    mujocoBench: { spin, run: (stepOn: StepThread) => run(stepOn).catch(showFailure) },
  });
} else {
  run('worker').catch(showFailure);
}

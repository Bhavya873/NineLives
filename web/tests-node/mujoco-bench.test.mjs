// The MuJoCo bench (web/bench/): its scene runs in the npm package with the car on its
// wheels, its limits are judged correctly, and none of it reaches the production build.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import loadMujoco from '@mujoco/mujoco';
import { build } from 'vite';

import { framesVerdict, LIMITS, physicsVerdict, sizeVerdict } from '../bench/limits.ts';
import {
  carPoses,
  checkCars,
  FLOATS_PER_POSE,
  freeCars,
  growFleet,
  resetCar,
  stepCars,
  timeSpeed,
  tyresDown,
} from '../bench/stepping.ts';
import { summarizeTimes } from '../src/shared/frame-times.ts';

const mujoco = await loadMujoco();
const sceneXml = readFileSync(new URL('../bench/car-scene.xml', import.meta.url), 'utf8');

/** `count` cars at the start of the scene, freed when the test ends. */
function makeCars(t, count) {
  const cars = [];
  growFleet(mujoco, sceneXml, cars, count);
  t.after(() => freeCars(cars));
  return cars;
}

test('the car rolls forward on all four wheels until it is restarted', (t) => {
  const [car] = makeCars(t, 1);

  stepCars(mujoco, [car], 1200);

  assert.equal(tyresDown(car), 4);
  assert.ok(car.data.qpos[0] > 50, `rolled ${car.data.qpos[0]} m in 10 s`);
  checkCars([car]);
});

test('each car has a model and state of its own', (t) => {
  const [first, second] = makeCars(t, 2);

  stepCars(mujoco, [first], 12);

  assert.notEqual(first.model, second.model);
  assert.ok(first.data.qpos[0] > second.data.qpos[0]);
});

test('poses are in the drawing axes: +Y up, +X forward, the left wheels at -Z', (t) => {
  const [car] = makeCars(t, 1);
  stepCars(mujoco, [car], 1);

  const { chassis, wheels } = carPoses(car);

  const [frontLeft, frontRight, rearLeft] = [0, 1, 2].map((wheel) =>
    wheels.subarray(wheel * FLOATS_PER_POSE, (wheel + 1) * FLOATS_PER_POSE),
  );
  assert.ok(Math.abs(chassis[1] - 0.59) < 0.05, `chassis height ${chassis[1]}`);
  assert.ok(Math.abs(chassis[6] - 1) < 0.01, 'the car starts level');
  assert.ok(frontLeft[0] > rearLeft[0], 'front wheels are ahead');
  assert.ok(frontLeft[2] < 0 && frontRight[2] > 0, 'left is -Z');
  assert.ok(frontLeft[1] < chassis[1], 'wheels hang below the chassis');
});

test('a car off the ground or with a broken state stops the run', (t) => {
  const [car] = makeCars(t, 1);
  car.data.qpos[2] = 5;
  stepCars(mujoco, [car], 1);
  assert.throws(() => checkCars([car]), /no wheel on the ground/);

  resetCar(mujoco, car);
  car.data.qvel[0] = Number.NaN;
  assert.throws(() => checkCars([car]), /no longer finite/);
});

test('a scene without the car says what is missing', () => {
  assert.throws(
    () => growFleet(mujoco, '<mujoco/>', [], 1),
    /nothing named "tyre_fl"; regenerate car-scene.xml/,
  );
});

test('a timed run reports the total and the steps of each car', (t) => {
  const cars = makeCars(t, 2);

  const speed = timeSpeed(mujoco, cars, { warmUpMs: 10, runMs: 50 });

  assert.equal(speed.cars, 2);
  assert.ok(speed.steps_per_s_per_car > 0);
  assert.ok(Math.abs(speed.total_steps_per_s - 2 * speed.steps_per_s_per_car) <= 1);
});

test('physics is met from 120 steps per second per car', () => {
  assert.equal(physicsVerdict(119.9), 'missed');
  assert.equal(physicsVerdict(120), 'met');
  assert.equal(physicsVerdict(120.1), 'met');
  assert.equal(physicsVerdict(undefined), 'not measured');
  assert.equal(physicsVerdict(Number.NaN), 'not measured');
});

test('frames need both the frame rate and the work time', () => {
  assert.equal(framesVerdict(58.9, 16.7), 'missed');
  assert.equal(framesVerdict(59, 16.7), 'met');
  assert.equal(framesVerdict(59.1, 16.6), 'met');
  assert.equal(framesVerdict(60, 16.8), 'missed');
  assert.equal(framesVerdict(60, undefined), 'not measured');
  assert.equal(framesVerdict(undefined, 5), 'not measured');
});

test('size is met up to 2.5 MB gzipped', () => {
  const limit = 2.5 * 1024 * 1024;
  assert.equal(LIMITS.gzipBytes, limit);
  assert.equal(sizeVerdict(limit - 1), 'met');
  assert.equal(sizeVerdict(limit), 'met');
  assert.equal(sizeVerdict(limit + 1), 'missed');
  assert.equal(sizeVerdict(undefined), 'not measured');
});

test('frame times are summarised by mean and percentiles', () => {
  const times = Array.from({ length: 100 }, (_, index) => 100 - index);

  assert.deepEqual(summarizeTimes(times), { mean: 50.5, median: 51, p95: 96, max: 100 });
  assert.throws(() => summarizeTimes([]), /No times/);
});

test('the production build has the game and neither the bench page nor MuJoCo', async () => {
  const webDir = fileURLToPath(new URL('..', import.meta.url));

  const built = await build({ root: webDir, build: { write: false }, logLevel: 'silent' });

  const output = [built].flat().flatMap((result) => result.output);
  const names = output.map((file) => file.fileName);
  assert.ok(names.includes('index.html'), 'the game page is built');
  const wasm = names.filter((name) => name.endsWith('.wasm'));
  assert.equal(wasm.length, 1, `wasm files: ${wasm}`);
  assert.match(wasm[0], /nl_wasm_bg/);
  for (const file of output) {
    assert.doesNotMatch(file.fileName, /mujoco|bench/i);
    if (/\.(js|css|html|json)$/.test(file.fileName)) {
      // The Runs page says its recordings are MuJoCo's, so only the library is barred there.
      const barred = /^(runs\.html|assets\/runs-)/.test(file.fileName)
        ? /@mujoco|mujoco[\w-]*\.wasm|bench\//i
        : /mujoco|bench\//i;
      // The game reads the car's size from its URDF, which has one element of settings for
      // MuJoCo: text the pages ignore, not the library. Anything else still fails.
      const text = String(file.code ?? file.source).replace(/<mujoco>[\s\S]*?<\/mujoco>/g, '');
      assert.doesNotMatch(text, barred, file.fileName);
    }
    for (const id of file.moduleIds ?? []) {
      assert.doesNotMatch(id, /@mujoco|\/web\/bench\//, file.fileName);
    }
  }
});

// The bench's module worker: loads MuJoCo, times it, and steps one car in real time for
// the page to draw.
import type { MainModule } from '@mujoco/mujoco';

import { planTicks } from '../src/game/game-loop.ts';
import { loadEngine, sceneXml, spinMs } from './engine.ts';
import type { Answer, FromWorker, Request } from './protocol.ts';
import {
  type Car,
  carPoses,
  checkCars,
  growFleet,
  resetCar,
  stepCars,
  timeSpeed,
} from './stepping.ts';

/** How often the real-time loop wakes, in ms. */
const LOOP_MS = 4;

const cars: Car[] = [];
let engine: MainModule | null = null;

function post(message: FromWorker, transfer: Transferable[] = []): void {
  (self as unknown as Worker).postMessage(message, transfer);
}

/** Steps the first car at the scene's own rate for `durationMs`, posting its pose. */
function drive(mujoco: MainModule, car: Car, durationMs: number): Promise<number> {
  const tickS: number = car.model.opt.timestep;
  resetCar(mujoco, car);
  const startMs = performance.now();
  let lastMs = startMs;
  let leftoverS = 0;
  let steps = 0;
  return new Promise((resolve, reject) => {
    const loop = (): void => {
      try {
        const nowMs = performance.now();
        const plan = planTicks(leftoverS, (nowMs - lastMs) / 1000, tickS);
        lastMs = nowMs;
        leftoverS = plan.leftoverS;
        if (plan.ticks > 0) {
          stepCars(mujoco, [car], plan.ticks);
          steps += plan.ticks;
          const poses = carPoses(car);
          post({ type: 'pose', ...poses }, [poses.chassis.buffer, poses.wheels.buffer]);
        }
        if (nowMs - startMs < durationMs) {
          setTimeout(loop, LOOP_MS);
          return;
        }
        checkCars([car]);
        resolve((steps * 1000) / (nowMs - startMs));
      } catch (error) {
        reject(error);
      }
    };
    loop();
  });
}

async function answer(request: Request): Promise<Answer<Request['type']>> {
  if (request.type === 'spin') {
    return spinMs();
  }
  engine ??= await loadEngine();
  if (request.type === 'load') {
    growFleet(engine, sceneXml, cars, 1);
    return null;
  }
  if (request.type === 'drive') {
    growFleet(engine, sceneXml, cars, 1);
    return drive(engine, cars[0]!, request.durationMs);
  }
  growFleet(engine, sceneXml, cars, request.count);
  if (request.type === 'speed') {
    return timeSpeed(engine, cars.slice(0, request.count), request.run);
  }
  // Every typed array is a view of the whole wasm memory.
  return (cars[0]!.data.qpos as Float64Array).buffer.byteLength;
}

self.onmessage = (event: MessageEvent<Request>) => {
  answer(event.data).then(
    (value) => post({ type: 'answer', value }),
    (error: unknown) => post({ type: 'error', message: String(error) }),
  );
};

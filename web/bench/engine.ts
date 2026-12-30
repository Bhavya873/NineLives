// The single-thread MuJoCo build and the bench scene, as the page and its worker load them.
// The multi-thread build needs cross-origin isolation headers, which the site does not send.
import loadMujoco, { type MainModule } from '@mujoco/mujoco';
import wasmUrl from '@mujoco/mujoco/mujoco.wasm?url';

import sceneXml from './car-scene.xml?raw';

export { sceneXml, wasmUrl };

export function loadEngine(): Promise<MainModule> {
  return loadMujoco({ locateFile: () => wasmUrl }) as Promise<MainModule>;
}

/** Milliseconds a fixed piece of arithmetic takes: shows how much a thread is slowed. */
export function spinMs(): number {
  const startMs = performance.now();
  let value = 1;
  for (let i = 0; i < 100_000_000; i += 1) {
    value = (value * 48271) % 2147483647;
  }
  // Using the result stops the loop being optimised away.
  if (value === 0) {
    throw new Error('The timing loop returned an impossible value');
  }
  return performance.now() - startMs;
}

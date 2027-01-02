// The crowd view (crowd.html): 256 cars in a grid, drawn with instancing, replaying the
// recorded drops of public/crowd/sample.json. The camera frames the whole grid in the
// #crowd box. Beside it, progress-panel.ts shows public/crowd/progress.json. `window.ninelivesCrowd` lets tests and scripts/measure-crowd-frame.mjs read it.
import { type Fog, type PerspectiveCamera, Vector3 } from 'three';

import { disposeSimpleCar, simpleCar } from '../render/car-model.ts';
import { gameCarSize, loadCar } from '../render/car-source.ts';
import { createArena } from '../render/scene.ts';
import { requireElement, setText } from '../shared/dom.ts';
import {
  type GridCars,
  SPACING_M,
  type Tally,
  createGridCars,
  gridCarRoles,
  setGridCar,
  updateGridCars,
} from './grid-cars.ts';
import { type CrowdSample } from './grid-playback.ts';
import { startProgressPanel } from './progress-panel.ts';

const CAR_COUNT = 256;
const ELEVATION_RAD = (56 * Math.PI) / 180;
/** Share of the view (in each direction) the grid may fill. */
const FILL = 0.96;
/** The column counts tried when laying out the grid. */
const MIN_COLUMNS = 6;
const MAX_COLUMNS = 40;
/** Height above the floor the frame must still include: the highest recorded drop. */
const HEADROOM_M = 8;

/** Frame timings of `measure`, in ms. */
interface FrameTimes {
  /** Updating the cars and drawing them, waiting for the GPU to finish. */
  work: number[];
  /** Time between animation frames (held at the display rate when the work is quick). */
  interval: number[];
}

/** The column count that lets the camera come closest, so the cars look biggest. */
function bestColumns(camera: PerspectiveCamera): number {
  let best = MIN_COLUMNS;
  let nearest = Infinity;
  for (let columns = MIN_COLUMNS; columns <= MAX_COLUMNS; columns += 1) {
    const distance = frameGrid(camera, columns);
    if (distance < nearest) {
      best = columns;
      nearest = distance;
    }
  }
  return best;
}

/** Moves `camera` so the grid of `columns` fills its view. */
function frameGrid(camera: PerspectiveCamera, columns: number): number {
  const halfX = (columns * SPACING_M) / 2;
  const halfZ = (Math.ceil(CAR_COUNT / columns) * SPACING_M) / 2;
  const corners = [-halfX, halfX].flatMap((x) =>
    [-halfZ, halfZ].flatMap((z) => [new Vector3(x, 0, z), new Vector3(x, HEADROOM_M, z)]),
  );
  const fits = (distance: number): boolean => {
    camera.position.set(0, distance * Math.sin(ELEVATION_RAD), distance * Math.cos(ELEVATION_RAD));
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld();
    return corners.every((corner) => {
      const seen = corner.clone().project(camera);
      return Math.abs(seen.x) <= FILL && Math.abs(seen.y) <= FILL;
    });
  };
  let near = 10;
  let far = 1200;
  for (let step = 0; step < 30; step += 1) {
    const middle = (near + far) / 2;
    if (fits(middle)) {
      far = middle;
    } else {
      near = middle;
    }
  }
  fits(far);
  return far;
}

async function start(): Promise<void> {
  const response = await fetch(`${import.meta.env.BASE_URL}crowd/sample.json`);
  if (!response.ok) {
    throw new Error('No crowd/sample.json: run `node scripts/make-crowd-sample.mjs`');
  }
  const sample = (await response.json()) as CrowdSample;

  const box = requireElement('crowd');
  const arena = createArena(box);
  const { renderer, scene, camera, backdrop } = arena;
  renderer.shadowMap.enabled = false;
  // The light car, as its collision shape until the model has loaded.
  const size = gameCarSize();
  const simple = simpleCar(size, 'light');
  const cars: GridCars = createGridCars(scene, sample, CAR_COUNT, simple);
  void loadCar('light', size).then((model) => {
    if (!model) return;
    setGridCar(cars, model);
    disposeSimpleCar(simple);
  });

  let columns = 1;
  const layOut = (): void => {
    // The canvas takes the #crowd box, not the window createArena sizes it to.
    renderer.setSize(box.clientWidth, box.clientHeight);
    camera.aspect = box.clientWidth / box.clientHeight;
    camera.far = 4000;
    // A far-off camera needs a near plane this far out, or the pads fight the floor.
    camera.near = 2;
    columns = bestColumns(camera);
    const distance = frameGrid(camera, columns);
    // The arena's fog and dome are sized for one car; push them out past the grid.
    const fog = scene.fog as Fog;
    fog.near = distance * 1.2;
    fog.far = distance * 3;
    backdrop.scale.setScalar(2);
    camera.updateProjectionMatrix();
  };

  setText(
    requireElement('crowd-status'),
    `${CAR_COUNT} cars replaying ${sample.drops.length} recorded drops. Ground travel is not shown.`,
  );
  const tallyLine = requireElement('crowd-tally');
  let tally: Tally = { flying: CAR_COUNT, landed: 0, crashed: 0 };
  const showTally = (): void => {
    setText(
      tallyLine,
      `${tally.landed} landed \u00b7 ${tally.crashed} crashed \u00b7 ${tally.flying} flying`,
    );
  };
  showTally();
  layOut();
  new ResizeObserver(layOut).observe(box);
  // createArena resizes the canvas to the window; this later listener puts it back even
  // when the box itself did not change.
  window.addEventListener('resize', layOut);

  const draw = (timeMs: number): void => {
    tally = updateGridCars(cars, sample.frames_per_second, columns, timeMs / 1000);
    renderer.render(scene, camera);
  };

  const loop = (timeMs: number): void => {
    draw(timeMs);
    showTally();
  };
  renderer.setAnimationLoop(loop);

  /**
   * Times `frames` animation frames, after `warmUp` frames that are thrown away. The page's
   * own loop is stopped meanwhile, so each timed frame is drawn once.
   */
  const measure = (frames: number, warmUp = 30): Promise<FrameTimes> => {
    const gl = renderer.getContext();
    const pixel = new Uint8Array(4);
    const times: FrameTimes = { work: [], interval: [] };
    renderer.setAnimationLoop(null);
    return new Promise((resolve) => {
      let seen = 0;
      let last = 0;
      const step = (timeMs: number): void => {
        const before = performance.now();
        draw(timeMs);
        // Reading a pixel back makes the CPU wait until the GPU has drawn the frame.
        gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
        if (seen >= warmUp) {
          times.work.push(performance.now() - before);
          times.interval.push(timeMs - last);
        }
        last = timeMs;
        seen += 1;
        if (times.work.length < frames) {
          requestAnimationFrame(step);
        } else {
          renderer.setAnimationLoop(loop);
          resolve(times);
        }
      };
      requestAnimationFrame(step);
    });
  };

  Object.assign(window, {
    ninelivesCrowd: {
      count: () => CAR_COUNT,
      carRoles: () => gridCarRoles(cars),
      columns: () => columns,
      tally: () => tally,
      drawCalls: () => renderer.info.render.calls,
      triangles: () => renderer.info.render.triangles,
      gpu: () => {
        const gl = renderer.getContext();
        const info = gl.getExtension('WEBGL_debug_renderer_info');
        return String(gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER));
      },
      measure,
    },
  });
}

// Apart from the crowd, so that a failure in either leaves the other working.
void startProgressPanel(`${import.meta.env.BASE_URL}crowd/progress.json`);

start().catch((error: unknown) => {
  console.error(error);
  setText(requireElement('crowd-status'), String(error));
});

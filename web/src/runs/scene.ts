// The 3D view: the run, the other run as a ghost, their paths, a metre grid, the recorded
// obstacles and the forces.
import * as T from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { ConvexGeometry } from 'three/addons/geometries/ConvexGeometry.js';

import { readCarSize } from '../render/car-model.ts';
import { loadCar } from '../render/car-source.ts';
import { buildCar, contactArrows, type Car } from './car.ts';
import type { Obstacle, Run } from './data.ts';
import { wheelAngles } from './series.ts';
import { cssColour } from './theme.ts';
import type { Urdf } from '../shared/urdf.ts';

export interface ViewOptions {
  ghost: boolean;
  plumes: boolean;
  forces: boolean;
  axes: boolean;
  path: boolean;
  follow: boolean;
  /** Draws the run's car as the licensed model instead of its collision shapes. */
  model: boolean;
}

export interface Scene {
  load(run: Run | null, ghost: Run | null): void;
  show(step: number, options: ViewOptions): void;
  /** Takes the colours of the current theme. */
  paint(): void;
}

interface Flight {
  run: Run;
  angles: number[][];
  path: T.Line;
}

/** How far the ground's grid of one metre squares reaches. */
const GRID_M = 80;

/** The smallest convex solid around a hull's corners. */
function hullGeometry(corners: number[]): T.BufferGeometry {
  const points = Array.from({ length: corners.length / 3 }, (_, i) =>
    new T.Vector3().fromArray(corners, i * 3),
  );
  return new ConvexGeometry(points);
}

function obstacleMesh(obstacle: Obstacle, material: T.Material): T.Object3D {
  let object: T.Object3D;
  if (obstacle.shape === 'box') {
    const [x = 0, y = 0, z = 0] = obstacle.half_size_m;
    object = new T.Mesh(new T.BoxGeometry(2 * x, 2 * y, 2 * z), material);
  } else if (obstacle.shape === 'hull') {
    object = new T.Mesh(hullGeometry(obstacle.points_m!), material);
  } else {
    // A plane faces its local +Y, as the grid does. It has no end, so the grid follows the car.
    object = new T.GridHelper(GRID_M, GRID_M);
  }
  object.position.fromArray(obstacle.position_m);
  object.quaternion.fromArray(obstacle.orientation_xyzw);
  object.name = obstacle.shape;
  return object;
}

/** Removes `object` and frees its geometry. */
function dispose(object: T.Object3D): void {
  object.traverse((part) => {
    if (part instanceof T.Mesh || part instanceof T.Line) part.geometry.dispose();
  });
  object.removeFromParent();
}

/** Removes a path or grid, which also owns its material. */
function disposeLine(line: T.Line): void {
  (line.material as T.Material).dispose();
  dispose(line);
}

/** Removes the contact arrows; each owns its materials. */
function disposeArrows(arrows: T.Group): void {
  for (const arrow of arrows.children) (arrow as T.ArrowHelper).dispose();
  arrows.removeFromParent();
}

interface Viewport {
  world: T.Scene;
  camera: T.PerspectiveCamera;
  orbit: OrbitControls;
  /** Draws once at the next frame, however often it is asked before then. */
  ask(): void;
}

/** The renderer, camera and lights on `canvas`, redrawn on demand and on resize. */
function createViewport(canvas: HTMLCanvasElement, drawn: () => void): Viewport {
  const renderer = new T.WebGLRenderer({ canvas, antialias: true, alpha: true });
  const world = new T.Scene();
  const camera = new T.PerspectiveCamera(38, 1, 0.1, 900);
  const orbit = new OrbitControls(camera, canvas);
  const sun = new T.DirectionalLight(0xffffff, 1.8);
  sun.position.set(-8, 22, 7);
  world.add(sun, new T.HemisphereLight(0xffffff, 0x777777, 1.6));

  let queued = false;
  const ask = () => {
    if (!queued) {
      requestAnimationFrame(() => {
        queued = false;
        renderer.render(world, camera);
        drawn();
      });
    }
    queued = true;
  };
  orbit.addEventListener('change', ask);
  new ResizeObserver(() => {
    const { clientWidth: width, clientHeight: height } = canvas;
    if (width === 0 || height === 0) return;
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio));
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    ask();
  }).observe(canvas);
  return { world, camera, orbit, ask };
}

function createMaterials() {
  const faint = { transparent: true, depthWrite: false };
  const plume = new T.MeshBasicMaterial({ ...faint, opacity: 0.7, side: T.DoubleSide });
  return {
    solid: {
      skin: new T.MeshStandardMaterial({ roughness: 0.8 }),
      edge: new T.LineBasicMaterial(),
      plume,
    },
    ghost: {
      skin: new T.MeshStandardMaterial({ ...faint, roughness: 0.8, opacity: 0.18 }),
      edge: new T.LineBasicMaterial({ ...faint, opacity: 0.8 }),
      plume,
    },
    block: new T.MeshStandardMaterial({ ...faint, roughness: 0.8, opacity: 0.5 }),
  };
}

/** Loads the car model at the first call and calls `ready` with its show switch. */
function modelLoader(car: Car, urdf: Urdf, ready: () => void, failed: () => void) {
  let asked = false;
  let show: ((on: boolean) => void) | null = null;
  const giveUp = () => {
    asked = false;
    failed();
  };
  const load = async () => {
    const model = await loadCar('full', readCarSize(urdf));
    if (!model) {
      giveUp();
      return;
    }
    show = car.addModel(model);
    ready();
  };
  return (on: boolean) => {
    if (on && !asked) {
      asked = true;
      load().catch((error: unknown) => {
        // readCarSize refused the recorded car; loadCar reports its own failures.
        console.error('Runs: the car model does not fit this car.', error);
        giveUp();
      });
    }
    show?.(on);
  };
}

/** Throws if the browser cannot start WebGL. `modelFailed` is told when the car model was
 * asked for and did not load. */
export function createScene(canvas: HTMLCanvasElement, urdf: Urdf, modelFailed: () => void): Scene {
  let shown: { step: number; options: ViewOptions } | null = null;
  const { world, camera, orbit, ask } = createViewport(canvas, () => {
    if (shown) canvas.dataset.step = String(shown.step);
  });
  const { solid, ghost: faded, block } = createMaterials();
  const car: Car = buildCar(urdf, solid);
  const ghostCar: Car = buildCar(urdf, faded);
  const axes = new T.AxesHelper(2.5);
  car.group.add(axes);
  world.add(car.group, ghostCar.group);
  const showModel = modelLoader(
    car,
    urdf,
    () => {
      if (shown) show(shown.step, shown.options);
    },
    modelFailed,
  );

  let flights: { run: Flight | null; ghost: Flight | null } = { run: null, ghost: null };
  let obstacles: T.Object3D[] = [];
  let arrows: T.Group | null = null;
  let pathColours = { run: '', ghost: '', force: '' };

  const flight = (run: Run, colour: string): Flight => {
    const points = Array.from({ length: run.steps }, (_, i) =>
      new T.Vector3().fromArray(run.position_m, i * 3),
    );
    const path = new T.Line(
      new T.BufferGeometry().setFromPoints(points),
      new T.LineBasicMaterial({ color: colour }),
    );
    world.add(path);
    return { run, angles: wheelAngles(run), path };
  };

  const show = (step: number, options: ViewOptions) => {
    shown = { step, options };
    const { run, ghost } = flights;
    car.group.visible = run !== null;
    ghostCar.group.visible = ghost !== null && options.ghost;
    for (const [one, model] of [
      [run, car],
      [ghost, ghostCar],
    ] as const) {
      if (!one) continue;
      model.pose(one.run, step, one.angles[Math.min(step, one.run.steps) - 1]!);
      one.path.visible = options.path && model.group.visible;
      if (!options.plumes) for (const mesh of model.plumes) mesh.visible = false;
    }
    showModel(options.model);
    axes.visible = options.axes;
    if (arrows) disposeArrows(arrows);
    arrows = null;
    if (run && options.forces) {
      arrows = contactArrows(run.run, step, pathColours.force);
      world.add(arrows);
    }
    if (run) {
      const at = car.group.position;
      // Whole metres, so the grid's lines stay where they are in the world.
      for (const grid of obstacles.filter((object) => object.name === 'plane')) {
        grid.position.x = Math.round(at.x);
        grid.position.z = Math.round(at.z);
      }
      if (options.follow) {
        const target = new T.Vector3(at.x, Math.max(1, at.y * 0.8), at.z);
        camera.position.add(target.clone().sub(orbit.target));
        orbit.target.copy(target);
        orbit.update();
      }
    }
    ask();
  };

  const paint = () => {
    pathColours = {
      run: cssColour('--new'),
      ghost: cssColour('--old'),
      force: cssColour('--bad'),
    };
    solid.skin.color.set(cssColour('--body'));
    solid.edge.color.set(cssColour('--ink'));
    faded.skin.color.set(pathColours.ghost);
    faded.edge.color.set(pathColours.ghost);
    solid.plume.color.set(cssColour('--new'));
    block.color.set(cssColour('--dim'));
    const grid = new T.Color(cssColour('--dim'));
    for (const object of obstacles) {
      if (object instanceof T.GridHelper) {
        object.material.vertexColors = false;
        object.material.color.copy(grid);
        object.material.opacity = 0.45;
        object.material.transparent = true;
        object.material.needsUpdate = true;
      }
    }
    for (const [one, colour] of [
      [flights.run, pathColours.run],
      [flights.ghost, pathColours.ghost],
    ] as const) {
      (one?.path.material as T.LineBasicMaterial | undefined)?.color.set(colour);
    }
    if (shown) show(shown.step, shown.options);
    ask();
  };

  return {
    show,
    paint,
    load(run, ghost) {
      for (const old of [flights.run, flights.ghost]) if (old) disposeLine(old.path);
      for (const object of obstacles) {
        if (object instanceof T.Line) disposeLine(object);
        else dispose(object);
      }
      flights = {
        run: run && flight(run, pathColours.run),
        ghost: ghost && flight(ghost, pathColours.ghost),
      };
      obstacles = (run?.obstacles ?? []).map((obstacle) => obstacleMesh(obstacle, block));
      if (obstacles.length > 0) world.add(...obstacles);
      shown = null;
      delete canvas.dataset.step;
      if (run) {
        orbit.target.set(run.position_m[0]!, 1.2, run.position_m[2]!);
        camera.position.copy(orbit.target).add(new T.Vector3(-7.5, 4.2, 10));
        orbit.update();
      }
      paint();
    },
  };
}

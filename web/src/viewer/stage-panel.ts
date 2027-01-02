// One stage of the training viewer on the page (plan: all-stages viewer): the worker that
// steps its eight checkpoint crowds, the poses it has posted, the course meshes, the pooled
// cars and the camera. The page draws every panel into its own rectangle of one canvas.
import { Group, PerspectiveCamera, type Scene, Vector3 } from 'three';

import { FLOATS_PER_POSE } from '../render/pose-blend.ts';
import type { CarParts } from '../render/car-model.ts';
import { buildCourseView, disposeCourseView } from '../render/course-view.ts';
import { CrowdOutcome } from '../wasm/nl_wasm.js';
import { type ArenaKind, followsCars, rowsShareSeeds, spreadsOnGrid } from './arena-choice.ts';
import {
  type CrowdView,
  GRID_SPACING_M,
  ROW_LABEL_GAP_M,
  type RowPoses,
  beginCrowdFrame,
  createCrowdView,
  endCrowdFrame,
  setRowSpacing,
  showRowLabels,
  updateCrowdRow,
} from './crowd-view.ts';
import { pickCrowdLeader } from './leader.ts';
import {
  type Box,
  CAR_RADIUS_M,
  FOV_DEG,
  MIN_HALF_M,
  VIEW_DIRECTION,
  carsBox,
  easeBox,
  fillingRowSpacing,
  fitCamera,
} from './panel-camera.ts';
import { advanceClock, newSnapshotClock, onSnapshot } from './snapshot-clock.ts';
import type {
  FromStageWorker,
  StageInit,
  StageRound,
  StageSnapshot,
  ToStageWorker,
} from './stage-protocol.ts';

/** How the camera of a course panel picks what to follow. */
export type CameraMode = 'crowd' | 'leader';

/** One stage panel. */
export interface StagePanel {
  arena: ArenaKind;
  /** The three.js layer the panel's cars and course are on. */
  layer: number;
  /** The stage's worker, or null when the browser could not start one (see `error`). */
  worker: Worker | null;
  camera: PerspectiveCamera;
  clock: ReturnType<typeof newSnapshotClock>;
  rowLabels: string[];
  carsPerCheckpoint: number;
  /** What the cars are drawn as now. */
  car: () => CarParts;
  scene: Scene;
  view: CrowdView | null;
  course: Group | null;
  /** How many course shapes are drawn (0 on the flat arenas). */
  shapeCount: number;
  round: number;
  /** The poses of each checkpoint row at the last two snapshots. */
  rows: RowPoses[];
  /** True until the first snapshot of a new round has arrived. */
  restart: boolean;
  /** True while any drop of the round is still flying. */
  running: boolean;
  /** Wall-clock ms the worker spends per physics tick (from its last snapshot). */
  stepMs: number;
  /** Landed and crashed cars of each checkpoint row. */
  landed: number[];
  crashed: number[];
  /** Cars of the whole crowd that have neither landed nor crashed yet (flying or driving). */
  flying: number;
  /** The box the camera frames now, or null before the first cars of a round. */
  framed: Box | null;
  /** How far, in m, the eased picture trails the cars' true box (0 with reduced motion). */
  lagM: number;
  /** The furthest-along car, for the leader camera. */
  leader: { x: number; y: number; z: number } | null;
  error: string | null;
  /** False while the stage has been told to stop (hidden tab, or another stage in focus). */
  stepping: boolean;
}

/** What a panel needs to start. */
interface StagePanelConfig {
  arena: ArenaKind;
  layer: number;
  policies: string[];
  rowLabels: string[];
  carsPerCheckpoint: number;
  car: () => CarParts;
  firstSeed: number;
  pauseBetweenMs: number;
}

/** Starts the stage's worker and returns its (still empty) panel. */
export function createStagePanel(scene: Scene, config: StagePanelConfig): StagePanel {
  const { worker, failure } = startWorker();
  const panel = newPanel(scene, config, worker, failure);
  if (worker === null) {
    console.error(`Stage ${config.arena}: ${failure ?? 'no worker'}`);
    return panel;
  }
  listenToWorker(panel, worker);
  const init: StageInit = {
    type: 'init',
    arena: config.arena,
    policies: config.policies,
    carsPerCheckpoint: config.carsPerCheckpoint,
    firstSeed: config.firstSeed,
    shared: rowsShareSeeds(config.arena),
    pauseBetweenMs: config.pauseBetweenMs,
  };
  send(panel, init);
  return panel;
}

/** An empty panel: its camera aimed, nothing drawn yet. */
function newPanel(
  scene: Scene,
  config: StagePanelConfig,
  worker: Worker | null,
  failure: string | null,
): StagePanel {
  const camera = new PerspectiveCamera(FOV_DEG, 1, 0.5, 1500);
  camera.layers.enable(config.layer);
  return {
    arena: config.arena,
    layer: config.layer,
    worker,
    camera,
    clock: newSnapshotClock(),
    rowLabels: config.rowLabels,
    carsPerCheckpoint: config.carsPerCheckpoint,
    car: config.car,
    scene,
    view: null,
    course: null,
    shapeCount: 0,
    round: -1,
    rows: [],
    restart: true,
    running: true,
    stepMs: 0,
    landed: config.policies.map(() => 0),
    crashed: config.policies.map(() => 0),
    flying: 0,
    framed: null,
    lagM: 0,
    leader: null,
    error: failure,
    stepping: true,
  };
}

/** Routes the worker's messages and errors into the panel. */
function listenToWorker(panel: StagePanel, worker: Worker): void {
  worker.onmessage = (event: MessageEvent<FromStageWorker>) => {
    const message = event.data;
    if (message.type === 'round') {
      onRound(panel, message);
    } else if (message.type === 'snap') {
      onStageSnapshot(panel, message);
    } else {
      panel.error = message.message;
      console.error(`Stage ${panel.arena}: ${message.message}`);
    }
  };
  worker.onerror = (event) => {
    panel.error = event.message || WORKER_LOAD_FAILED;
    console.error(`Stage ${panel.arena} worker: ${panel.error}`);
  };
  worker.onmessageerror = () => {
    panel.error = 'a worker message could not be read';
  };
}

function send(panel: StagePanel, message: ToStageWorker): void {
  panel.worker?.postMessage(message);
}

/** What the page says when a worker's script could not be loaded or started. */
const WORKER_LOAD_FAILED =
  'the stage worker could not start (blocked, or the browser has no module workers)';

/** Starts a stage worker, or says why it could not. */
function startWorker(): { worker: Worker | null; failure: string | null } {
  if (typeof Worker === 'undefined') {
    return { worker: null, failure: WORKER_LOAD_FAILED };
  }
  try {
    // The URL must stay inline in this call: Vite only bundles a worker it can see here.
    const worker = new Worker(new URL('./stage-worker.ts', import.meta.url), { type: 'module' });
    return { worker, failure: null };
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    return { worker: null, failure: `${WORKER_LOAD_FAILED}: ${reason}` };
  }
}

/** Starts or stops the stage's stepping (a stage nobody can see does not need to run). */
export function setStageRunning(panel: StagePanel, on: boolean): void {
  panel.stepping = on;
  send(panel, { type: 'run', on });
}

/** A new round: builds the pooled cars the first time, and the new course. */
function onRound(panel: StagePanel, message: StageRound): void {
  if (!panel.view) {
    panel.view = createCrowdView(
      panel.scene,
      panel.rowLabels,
      panel.carsPerCheckpoint,
      message.wheelsPerCar,
      panel.car(),
      panel.layer,
    );
    panel.view.spreadOnGrid = spreadsOnGrid(panel.arena);
  }
  if (panel.course) {
    panel.scene.remove(panel.course);
    disposeCourseView(panel.course);
    panel.course = null;
  }
  if (message.shapes !== null) {
    panel.course = buildCourseView(message.shapes);
    panel.course.traverse((object) => object.layers.set(panel.layer));
    panel.scene.add(panel.course);
  }
  panel.shapeCount = panel.course?.children.length ?? 0;
  panel.round = message.round;
  panel.restart = true;
  panel.framed = null;
}

/** New poses: the old latest become the previous, so the picture can blend between them. */
function onStageSnapshot(panel: StagePanel, message: StageSnapshot): void {
  const restart = panel.restart;
  message.rows.forEach((snapshot, index) => {
    const current = panel.rows[index];
    if (snapshot) {
      panel.rows[index] =
        !current || restart
          ? {
              previousChassis: snapshot.chassis,
              latestChassis: snapshot.chassis,
              previousWheels: snapshot.wheels,
              latestWheels: snapshot.wheels,
              outcomes: snapshot.outcomes,
            }
          : {
              previousChassis: current.latestChassis,
              latestChassis: snapshot.chassis,
              previousWheels: current.latestWheels,
              latestWheels: snapshot.wheels,
              outcomes: snapshot.outcomes,
            };
    } else if (current) {
      // The row finished: it holds still.
      current.previousChassis = current.latestChassis;
      current.previousWheels = current.latestWheels;
    }
  });
  onSnapshot(panel.clock, message.simTimeS, restart);
  panel.restart = false;
  panel.running = message.running;
  panel.stepMs = message.stepMs;
}

/** Places the panel's cars between the last two snapshots, for a frame of `realDtS` seconds.
 * Call once per frame, before rendering the panel. */
export function updateStagePanel(panel: StagePanel, realDtS: number): void {
  const { view } = panel;
  if (!view || panel.rows.length === 0) {
    return;
  }
  const blend = advanceClock(panel.clock, realDtS);
  let flying = 0;
  beginCrowdFrame(view);
  panel.rows.forEach((row, index) => {
    updateCrowdRow(view, index, row, blend);
    panel.landed[index] = count(row.outcomes, CrowdOutcome.Landed);
    panel.crashed[index] = count(row.outcomes, CrowdOutcome.Crashed);
    flying += count(row.outcomes, CrowdOutcome.Running);
  });
  endCrowdFrame(view);
  panel.flying = flying;
  const leader = pickCrowdLeader(
    panel.rows.map((row) => ({ poses: row.latestChassis, outcomes: row.outcomes })),
    FLOATS_PER_POSE,
  );
  const car = leader ? view.cars[leader.row * panel.carsPerCheckpoint + leader.car] : undefined;
  panel.leader = car ? { x: car.at.x, y: car.at.y, z: car.at.z } : null;
}

/** The room kept above each drop grid, in m: the flat drops start up to 8 m up and most well
 * under 6 m (scenarios.toml); the cars on their side start on the floor. */
const GRID_TOP_M: Partial<Record<ArenaKind, number>> = { flat: 6, side: 2 };
/** The farthest apart the rows of a drop grid move, in m. */
const MAX_ROW_SPACING_M = 11;

/** The box of a drop grid with its rows `rowSpacingM` apart; `labels` leaves room for the
 * row labels on the left. */
function gridBox(panel: StagePanel, labels: boolean, rowSpacingM: number): Box {
  const half = (cars: number, spacing: number) => ((cars - 1) / 2) * spacing + CAR_RADIUS_M;
  const x = half(panel.carsPerCheckpoint, GRID_SPACING_M);
  const z = half(panel.rowLabels.length, rowSpacingM);
  const labelRoom = labels ? ROW_LABEL_GAP_M : 0;
  return { min: [-x - labelRoom, 0, -z], max: [x, GRID_TOP_M[panel.arena] ?? 2, z] };
}

/** The box of a drop grid laid out to fill the view's shape. */
function fillingGridBox(panel: StagePanel, labels: boolean): Box {
  const spacing = fillingRowSpacing(
    (rowSpacing) => gridBox(panel, labels, rowSpacing),
    VIEW_DIRECTION[panel.arena],
    panel.camera.aspect,
    GRID_SPACING_M,
    MAX_ROW_SPACING_M,
  );
  if (panel.view) {
    setRowSpacing(panel.view, spacing);
  }
  return gridBox(panel, labels, spacing);
}

/** The cars the camera should keep in view: on a course the ones still going, elsewhere
 * every car that has not crashed. */
function framedCars(panel: StagePanel, mode: CameraMode): number[] {
  const points: number[] = [];
  if (mode === 'leader' && followsCars(panel.arena) && panel.leader) {
    return [panel.leader.x, panel.leader.y, panel.leader.z];
  }
  panel.rows.forEach((row, index) => {
    row.outcomes.forEach((outcome, car) => {
      const wanted = followsCars(panel.arena)
        ? outcome === CrowdOutcome.Running
        : outcome !== CrowdOutcome.Crashed;
      const at = panel.view?.cars[index * panel.carsPerCheckpoint + car]?.at;
      if (wanted && at) {
        points.push(at.x, at.y, at.z);
      }
    });
  });
  return points;
}

/** The largest distance between two boxes' matching faces, in m. */
function boxGap(a: Box, b: Box): number {
  return Math.max(
    ...a.min.map((value, i) => Math.abs(value - (b.min[i] ?? 0))),
    ...a.max.map((value, i) => Math.abs(value - (b.max[i] ?? 0))),
  );
}

/** Points the panel's camera at its cars so they fill the view. `dtS` eases the picture as
 * the cars move; 0 jumps straight there (reduced motion, a new round). */
export function aimStageCamera(
  panel: StagePanel,
  mode: CameraMode,
  labels: boolean,
  dtS: number,
): void {
  if (spreadsOnGrid(panel.arena)) {
    panel.framed = fillingGridBox(panel, labels);
  } else {
    const goal = carsBox(framedCars(panel, mode), MIN_HALF_M[panel.arena]);
    // Once every car has finished, the last framing holds.
    if (goal) {
      panel.framed = panel.framed && dtS > 0 ? easeBox(panel.framed, goal, dtS) : goal;
      panel.lagM = boxGap(panel.framed, goal);
    }
  }
  if (!panel.framed) {
    return;
  }
  const { position, target } = fitCamera(
    panel.framed,
    VIEW_DIRECTION[panel.arena],
    panel.camera.aspect,
  );
  panel.camera.position.set(...position);
  panel.camera.lookAt(...target);
}

/** Matches the panel's camera to the view it is drawn into, and sizes its row labels. */
export function setStageView(
  panel: StagePanel,
  width: number,
  height: number,
  labels: boolean,
): void {
  const aspect = width / Math.max(1, height);
  if (Math.abs(panel.camera.aspect - aspect) > 1e-6) {
    panel.camera.aspect = aspect;
    panel.camera.updateProjectionMatrix();
  }
  if (panel.view) {
    showRowLabels(panel.view, labels, height, FOV_DEG);
  }
}

/** How much of the view's width and height the framed cars span, 0..1 each, measured from
 * where they are drawn (for the tests). */
export function viewShare(panel: StagePanel, mode: CameraMode): { width: number; height: number } {
  const points = framedCars(panel, mode);
  if (points.length === 0) {
    return { width: 0, height: 0 };
  }
  panel.camera.updateMatrixWorld();
  const right = new Vector3().setFromMatrixColumn(panel.camera.matrixWorld, 0);
  const up = new Vector3().setFromMatrixColumn(panel.camera.matrixWorld, 1);
  const min = [1, 1];
  const max = [-1, -1];
  const point = new Vector3();
  for (let i = 0; i < points.length; i += 3) {
    for (const [axis, sign] of [
      [right, -1],
      [right, 1],
      [up, -1],
      [up, 1],
    ] as const) {
      point
        .set(points[i] ?? 0, points[i + 1] ?? 0, points[i + 2] ?? 0)
        .addScaledVector(axis, sign * CAR_RADIUS_M)
        .project(panel.camera);
      [point.x, point.y].forEach((value, k) => {
        min[k] = Math.max(-1, Math.min(min[k] ?? 1, value));
        max[k] = Math.min(1, Math.max(max[k] ?? -1, value));
      });
    }
  }
  return {
    width: Math.max(0, (max[0] ?? 0) - (min[0] ?? 0)) / 2,
    height: Math.max(0, (max[1] ?? 0) - (min[1] ?? 0)) / 2,
  };
}

/** Cars landed and crashed over the panel's whole crowd. */
export function stageTotals(panel: StagePanel): { landed: number; crashed: number } {
  return {
    landed: panel.landed.reduce((sum, value) => sum + value, 0),
    crashed: panel.crashed.reduce((sum, value) => sum + value, 0),
  };
}

/** How many of `outcomes` equal `outcome`. */
function count(outcomes: Uint8Array, outcome: CrowdOutcome): number {
  let total = 0;
  for (const value of outcomes) {
    if (value === outcome) {
      total += 1;
    }
  }
  return total;
}

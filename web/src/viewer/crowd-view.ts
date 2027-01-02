// Draws the training viewer's crowd (SPEC §11.6): one translucent car per drop, one row of
// cars per checkpoint. On the flat arenas each car has its own spot on a grid (the sim runs
// every car at the arena centre): it falls, turns and lands on that spot, so sideways travel
// is not drawn, and a label at the start of each row gives the checkpoint's training steps.
// On the courses the cars are drawn where they really are. Crashed cars fade out.
// Every mesh of the car is one InstancedMesh shared by the whole crowd (and wheels of one
// shape share theirs), in a flying and a crashed version, so the 64 cars cost a few dozen draw
// calls instead of over a thousand. Poses are blended between the last two physics ticks so
// motion is smooth.
import {
  CanvasTexture,
  type InstancedBufferAttribute,
  InstancedMesh,
  type Material,
  Matrix4,
  Mesh,
  type Quaternion,
  type Scene,
  SRGBColorSpace,
  Sprite,
  SpriteMaterial,
  Vector3,
} from 'three';

import type { CarParts } from '../render/car-model.ts';
import { blendPose, newBlendedPose } from '../render/pose-blend.ts';
import { type Placement, placeParts } from './car-parts.ts';

/** Metres between neighbouring cars along a row, and the least between rows. */
export const GRID_SPACING_M = 5.3;
/** How far left of its row's first car a label sits, in m. */
export const ROW_LABEL_GAP_M = 5.2;
/** How see-through a car is while it flies or after it lands. */
const FLYING_OPACITY = 0.7;
/** How faint a crashed car becomes. */
const CRASHED_OPACITY = 0.3;
/** The `CrowdOutcome` value for a crash (crates/nl-wasm/src/crowd.rs). */
const OUTCOME_CRASHED = 2;
/** Row label height on screen, in CSS pixels (its text is then 15 px). */
const LABEL_SCREEN_PX = 20;
/** Label canvas size, in pixels. */
const LABEL_CANVAS_PX: [number, number] = [128, 56];

/** A see-through copy of each of the car's materials, shared by every slot that uses it. */
type Looks = Map<Material, { flying: Material; crashed: Material }>;

/** One part of the car, drawn for the whole crowd by two instanced meshes. */
interface Slot {
  flying: InstancedMesh;
  crashed: InstancedMesh;
  /** Instances written so far this frame. */
  flyingCount: number;
  crashedCount: number;
}

/** One car: its spot on the grid and where it was last drawn. */
interface GhostCar {
  gridOffset: Vector3;
  at: Vector3;
  crashed: boolean;
}

/** The whole drawn crowd: one row of `carsPerRow` cars per checkpoint. */
export interface CrowdView {
  cars: GhostCar[];
  carsPerRow: number;
  wheelCount: number;
  scene: Scene;
  layer: number;
  looks: Looks;
  body: Placement<Slot>[];
  /** One list of placements for each wheel of the car. */
  wheels: Placement<Slot>[][];
  slots: Slot[];
  /** True to draw each car on its grid spot; false to draw it where it is. */
  spreadOnGrid: boolean;
  /** One label per checkpoint row, at the start of the row (grid only). */
  rowLabels: Sprite[];
}

/** Reused for each car's drawing offset. */
const offset = new Vector3();
const UNIT_SCALE = new Vector3(1, 1, 1);

/** Reused each frame so placing cars allocates nothing. */
const pose = newBlendedPose();
const placed = new Matrix4();
const instance = new Matrix4();

/** The grid spot of car `column` in row `row`, of `rows` rows of `columns` cars. */
function gridSpot(row: number, column: number, rows: number, columns: number): Vector3 {
  return new Vector3(
    (column - (columns - 1) / 2) * GRID_SPACING_M,
    0,
    (row - (rows - 1) / 2) * GRID_SPACING_M,
  );
}

/** Moves the rows of the grid (cars and labels) `spacingM` apart. */
export function setRowSpacing(view: CrowdView, spacingM: number): void {
  const rows = view.rowLabels.length;
  view.cars.forEach((car, index) => {
    car.gridOffset.z = (Math.floor(index / view.carsPerRow) - (rows - 1) / 2) * spacingM;
  });
  view.rowLabels.forEach((label, row) => {
    label.position.z = (row - (rows - 1) / 2) * spacingM;
  });
}

/** One label sprite per row, hidden until `showRowLabels` sizes it. */
function createRowLabels(
  scene: Scene,
  texts: string[],
  carsPerRow: number,
  layer: number,
): Sprite[] {
  return texts.map((text, row) => {
    const map = new CanvasTexture(drawLabel(text));
    map.colorSpace = SRGBColorSpace;
    const material = new SpriteMaterial({
      map,
      depthTest: false,
      sizeAttenuation: false,
      fog: false,
      toneMapped: false,
    });
    const label = new Sprite(material);
    label.position.copy(gridSpot(row, 0, texts.length, carsPerRow));
    label.position.x -= ROW_LABEL_GAP_M;
    label.position.y = 1;
    label.layers.set(layer);
    label.visible = false;
    scene.add(label);
    return label;
  });
}

/** Shows or hides the row labels, keeping them the same size on screen in a view
 * `viewHeightPx` tall seen with a vertical field of view of `fovDeg`. */
export function showRowLabels(
  view: CrowdView,
  on: boolean,
  viewHeightPx: number,
  fovDeg: number,
): void {
  const tall =
    (LABEL_SCREEN_PX * 2 * Math.tan((fovDeg * Math.PI) / 360)) / Math.max(1, viewHeightPx);
  for (const label of view.rowLabels) {
    label.visible = on && view.spreadOnGrid;
    label.scale.set((tall * LABEL_CANVAS_PX[0]) / LABEL_CANVAS_PX[1], tall, 1);
  }
}

/** Builds one row of `carsPerRow` cars per label in `rowLabels`, drawn as `car`, and adds them
 * to `scene`, on three.js layer `layer` (a camera draws them only if it has that layer
 * enabled). `wheelCount` is the number of wheel poses the sim gives for each car. */
export function createCrowdView(
  scene: Scene,
  rowLabels: string[],
  carsPerRow: number,
  wheelCount: number,
  car: CarParts,
  layer = 0,
): CrowdView {
  const cars = rowLabels.flatMap((_, row) =>
    Array.from({ length: carsPerRow }, (__, column) => ({
      gridOffset: gridSpot(row, column, rowLabels.length, carsPerRow),
      at: new Vector3(),
      crashed: false,
    })),
  );
  const view: CrowdView = {
    cars,
    carsPerRow,
    wheelCount,
    scene,
    layer,
    looks: new Map(),
    body: [],
    wheels: [],
    slots: [],
    spreadOnGrid: true,
    rowLabels: createRowLabels(scene, rowLabels, carsPerRow, layer),
  };
  setCrowdCar(view, car);
  return view;
}

/** Draws the crowd as `car` from the next frame on, in place of what it was drawn as. */
export function setCrowdCar(view: CrowdView, car: CarParts): void {
  if (car.wheels.length !== view.wheelCount) {
    throw new Error(`The car has ${car.wheels.length} wheels and the sim ${view.wheelCount}`);
  }
  for (const slot of view.slots) {
    for (const mesh of [slot.flying, slot.crashed]) {
      view.scene.remove(mesh);
      mesh.dispose();
    }
  }
  const [body = [], ...wheels] = placeParts([car.body, ...car.wheels], (mesh, copies) =>
    createSlot(view, mesh, copies * view.cars.length),
  );
  view.body = body;
  view.wheels = wheels;
  view.slots = [...new Set([...wheels.flat(), ...body].map((placement) => placement.shared))];
  setDrawOrder(wheels.flat(), body);
}

/** The roles (car-mesh.ts) of the parts the crowd's car is drawn with, each once. */
export function crowdCarRoles(view: CrowdView): string[] {
  return [...new Set(view.slots.map((slot) => slot.flying.name))];
}

/** Starts a frame: every instanced mesh will be refilled by `updateCrowdRow`. */
export function beginCrowdFrame(view: CrowdView): void {
  for (const slot of view.slots) {
    slot.flyingCount = 0;
    slot.crashedCount = 0;
  }
}

/** Ends a frame: tells three.js how many instances each mesh draws and to upload them. */
export function endCrowdFrame(view: CrowdView): void {
  for (const slot of view.slots) {
    commit(slot.flying, slot.flyingCount);
    commit(slot.crashed, slot.crashedCount);
  }
}

function commit(mesh: InstancedMesh, count: number): void {
  mesh.count = count;
  mesh.visible = count > 0;
  if (count > 0) {
    (mesh.instanceMatrix as InstancedBufferAttribute).addUpdateRange(0, count * 16);
    mesh.instanceMatrix.needsUpdate = true;
  }
}

/** The poses of one row at the last two physics ticks. `previous` is where the cars were one
 * tick before `latest`; the picture is `blend` (0..1) of the way from one to the other.
 * `chassis` has one pose per car, `wheels` one per wheel, `outcomes` one code per car. */
export interface RowPoses {
  previousChassis: Float32Array;
  latestChassis: Float32Array;
  previousWheels: Float32Array;
  latestWheels: Float32Array;
  outcomes: Uint8Array;
}

/** Places row `row`'s cars between their last two sim poses and fades the ones that crashed.
 * Call between `beginCrowdFrame` and `endCrowdFrame`. */
export function updateCrowdRow(view: CrowdView, row: number, poses: RowPoses, blend: number): void {
  for (let index = 0; index < view.carsPerRow; index += 1) {
    const car = view.cars[row * view.carsPerRow + index];
    if (!car) {
      return;
    }
    const crashed = poses.outcomes[index] === OUTCOME_CRASHED;
    blendPose(poses.previousChassis, poses.latestChassis, index, blend, pose);
    // On the grid, take the car's own sideways travel out again, wheels and all.
    if (view.spreadOnGrid) {
      offset.copy(car.gridOffset).sub(pose.position);
      offset.y = 0;
    } else {
      offset.set(0, 0, 0);
    }
    car.at.copy(pose.position).add(offset);
    car.crashed = crashed;
    place(view.body, pose, offset, crashed);
    view.wheels.forEach((placements, wheel) => {
      const wheelIndex = index * view.wheelCount + wheel;
      blendPose(poses.previousWheels, poses.latestWheels, wheelIndex, blend, pose);
      place(placements, pose, offset, crashed);
    });
  }
}

/** Adds one instance of every placement at `at` (plus `offset`), to the crashed or flying mesh. */
function place(
  placements: Placement<Slot>[],
  at: { position: Vector3; rotation: Quaternion },
  offset: Vector3,
  crashed: boolean,
): void {
  placed.compose(at.position.add(offset), at.rotation, UNIT_SCALE);
  for (const { shared: slot, local } of placements) {
    instance.multiplyMatrices(placed, local);
    if (crashed) {
      slot.crashed.setMatrixAt(slot.crashedCount, instance);
      slot.crashedCount += 1;
    } else {
      slot.flying.setMatrixAt(slot.flyingCount, instance);
      slot.flyingCount += 1;
    }
  }
}

/** Sets each slot's render order. three.js draws see-through meshes back to front by the
 * centre of each mesh's own geometry, so the old per-mesh cars drew low parts first (dark
 * trim, then paint, then glass) when seen from above. Instanced meshes share one object
 * position, so that order is fixed here: wheels first, then lowest geometry centre first
 * (equal heights keep their build order). Crashed copies go under the flying ones. */
function setDrawOrder(wheels: Placement<Slot>[], body: Placement<Slot>[]): void {
  const height = ({ shared: slot, local }: Placement<Slot>): number => {
    const geometry = slot.flying.geometry;
    geometry.computeBoundingSphere();
    return geometry.boundingSphere?.center.clone().applyMatrix4(local).y ?? 0;
  };
  const ordered = [...wheels, ...[...body].sort((a, b) => height(a) - height(b))];
  [...new Set(ordered.map((placement) => placement.shared))].forEach((slot, rank) => {
    slot.crashed.renderOrder = 2 * rank;
    slot.flying.renderOrder = 2 * rank + 1;
  });
}

/** The label colours: theme.css's --slate and --sand (a canvas cannot read CSS variables cheaply). */
const LABEL_SLATE = '#15191f';
const LABEL_SAND = '#f1ede2';
const LABEL_FONT_PX = 42;

/** A canvas with `text` on a slate ticket, for a row's label. */
function drawLabel(text: string): HTMLCanvasElement {
  const canvas = document.createElement('canvas');
  [canvas.width, canvas.height] = LABEL_CANVAS_PX;
  const context = canvas.getContext('2d');
  if (context) {
    context.fillStyle = LABEL_SLATE;
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = LABEL_SAND;
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    context.font = `700 ${LABEL_FONT_PX}px "Barlow Condensed", "Arial Narrow", sans-serif`;
    context.fillText(text, canvas.width / 2, canvas.height / 2 + 2);
  }
  return canvas;
}

/** A flying and a crashed instanced mesh of `mesh` with room for `capacity` instances, both
 * added to the view's scene. Crowd cars cast no shadows: the arena's shadow box covers only
 * the middle of the grid. */
function createSlot(view: CrowdView, mesh: Mesh, capacity: number): Slot {
  const original = mesh.material as Material;
  let look = view.looks.get(original);
  if (!look) {
    look = {
      flying: seeThrough(original, FLYING_OPACITY),
      crashed: seeThrough(original, CRASHED_OPACITY),
    };
    view.looks.set(original, look);
  }
  const make = (material: Material) => {
    const instances = new InstancedMesh(mesh.geometry, material, capacity);
    instances.name = mesh.name;
    instances.castShadow = false;
    instances.frustumCulled = false;
    instances.layers.set(view.layer);
    instances.count = 0;
    instances.visible = false;
    view.scene.add(instances);
    return instances;
  };
  return {
    flying: make(look.flying),
    crashed: make(look.crashed),
    flyingCount: 0,
    crashedCount: 0,
  };
}

/** A see-through copy of `material`. */
function seeThrough(material: Material, opacity: number): Material {
  const copy = material.clone();
  copy.transparent = true;
  copy.opacity = opacity;
  copy.depthWrite = false;
  return copy;
}

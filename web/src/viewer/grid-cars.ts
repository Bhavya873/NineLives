// The crowd grid's meshes: one InstancedMesh per part of the car (wheels of one shape share
// theirs), so any number of cars costs the same few draw calls, plus one floor pad per car that shows how
// its drop ended.
import {
  Color,
  InstancedMesh,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  PlaneGeometry,
  Quaternion,
  type Scene,
  Vector3,
} from 'three';

import type { CarParts } from '../render/car-model.ts';
import { blendPose, newBlendedPose } from '../render/pose-blend.ts';
import { type Placement, placeParts } from './car-parts.ts';
import {
  type CrowdSample,
  type Drop,
  FLOATS_PER_POSE,
  cellCentre,
  frameAt,
} from './grid-playback.ts';

/** Metres between cell centres: a car is about 4.3 m long. */
export const SPACING_M = 7;
const PAD_M = SPACING_M - 0.8;

const PAD_FLYING = new Color('#46627f');
const PAD_LANDED = new Color('#3f9d6b');
const PAD_CRASHED = new Color('#c0392b');

/** How many cars are in each state this frame. */
export interface Tally {
  flying: number;
  landed: number;
  crashed: number;
}

/** Everything drawn for the grid. */
export interface GridCars {
  count: number;
  scene: Scene;
  body: Placement<InstancedMesh>[];
  /** One list of placements for each wheel mount. */
  wheels: Placement<InstancedMesh>[][];
  pads: InstancedMesh;
  /** Each drop's poses as floats, and the same shifted by one frame for blending. */
  tracks: { drop: Drop; now: Float32Array; next: Float32Array }[];
  mounts: Matrix4[];
}

const UNIT = new Vector3(1, 1, 1);
const pose = newBlendedPose();
const placed = new Matrix4();
const wheelPlaced = new Matrix4();
const instance = new Matrix4();

/** Builds the instanced meshes for `count` cars replaying `sample`, drawn as `car`, and adds
 * them to `scene`. */
export function createGridCars(
  scene: Scene,
  sample: CrowdSample,
  count: number,
  car: CarParts,
): GridCars {
  const tracks = sample.drops.map((drop) => {
    const now = new Float32Array(drop.poses);
    const next = new Float32Array(now.length);
    next.set(now.subarray(FLOATS_PER_POSE));
    next.set(now.subarray(now.length - FLOATS_PER_POSE), now.length - FLOATS_PER_POSE);
    return { drop, now, next };
  });
  const mounts = sample.wheel_mounts.map((mount) =>
    new Matrix4().compose(
      new Vector3().fromArray(mount, 0),
      new Quaternion().fromArray(mount, 3),
      UNIT,
    ),
  );
  const pads = new InstancedMesh(
    new PlaneGeometry(PAD_M, PAD_M).rotateX(-Math.PI / 2),
    new MeshBasicMaterial({ transparent: true, opacity: 0.45, depthWrite: false }),
    count,
  );
  pads.frustumCulled = false;
  scene.add(pads);
  const cars: GridCars = { count, scene, body: [], wheels: [], pads, tracks, mounts };
  setGridCar(cars, car);
  return cars;
}

/** Draws the grid as `car` from the next update on, in place of what it was drawn as. */
export function setGridCar(cars: GridCars, car: CarParts): void {
  if (car.wheels.length !== cars.mounts.length) {
    throw new Error(`The car has ${car.wheels.length} wheels and the drops ${cars.mounts.length}`);
  }
  for (const mesh of meshesOf(cars)) {
    cars.scene.remove(mesh);
    mesh.dispose();
  }
  const [body = [], ...wheels] = placeParts([car.body, ...car.wheels], (mesh, copies) =>
    createInstances(cars.scene, mesh, copies * cars.count),
  );
  cars.body = body;
  cars.wheels = wheels;
}

/** The roles (car-mesh.ts) of the parts the grid's car is drawn with, each once. */
export function gridCarRoles(cars: GridCars): string[] {
  return [...new Set([...meshesOf(cars)].map((mesh) => mesh.name))];
}

/** The instanced meshes the car is drawn with, each once. */
function meshesOf(cars: GridCars): Set<InstancedMesh> {
  return new Set([...cars.body, ...cars.wheels.flat()].map((placement) => placement.shared));
}

/** An instanced mesh of `mesh` with room for `capacity` copies, added to the scene. */
function createInstances(scene: Scene, mesh: Mesh, capacity: number): InstancedMesh {
  const instances = new InstancedMesh(mesh.geometry, mesh.material, capacity);
  instances.name = mesh.name;
  // The instances are spread far beyond the geometry's own bounds.
  instances.frustumCulled = false;
  scene.add(instances);
  return instances;
}

/** Places every car at `timeS` on a grid of `columns` and returns the tally. Each car stays
 * over its own cell: its height and attitude are the recorded ones, its travel is not drawn. */
export function updateGridCars(
  cars: GridCars,
  framesPerSecond: number,
  columns: number,
  timeS: number,
): Tally {
  const tally = { flying: 0, landed: 0, crashed: 0 };
  for (let car = 0; car < cars.count; car += 1) {
    const track = cars.tracks[car % cars.tracks.length];
    if (!track) {
      continue;
    }
    const frameCount = track.now.length / FLOATS_PER_POSE;
    const at = frameAt(car, frameCount, framesPerSecond, timeS);
    blendPose(track.now, track.next, at.frame, at.blend, pose);
    const [x, z] = cellCentre(car, cars.count, columns, SPACING_M);
    pose.position.x = x;
    pose.position.z = z;
    placed.compose(pose.position, pose.rotation, UNIT);
    place(cars.body, car, placed);
    cars.mounts.forEach((mount, wheel) => {
      wheelPlaced.multiplyMatrices(placed, mount);
      place(cars.wheels[wheel] ?? [], car, wheelPlaced);
    });

    const crashed = at.ended && track.drop.outcome === 'crashed';
    const landed = at.ended && track.drop.outcome === 'landed';
    tally[crashed ? 'crashed' : landed ? 'landed' : 'flying'] += 1;
    cars.pads.setMatrixAt(car, instance.makeTranslation(x, 0.02, z));
    cars.pads.setColorAt(car, crashed ? PAD_CRASHED : landed ? PAD_LANDED : PAD_FLYING);
  }
  for (const mesh of meshesOf(cars)) {
    mesh.instanceMatrix.needsUpdate = true;
  }
  cars.pads.instanceMatrix.needsUpdate = true;
  if (cars.pads.instanceColor) {
    cars.pads.instanceColor.needsUpdate = true;
  }
  return tally;
}

function place(placements: Placement<InstancedMesh>[], car: number, at: Matrix4): void {
  for (const { shared, local, copy, copies } of placements) {
    shared.setMatrixAt(car * copies + copy, instance.multiplyMatrices(at, local));
  }
}

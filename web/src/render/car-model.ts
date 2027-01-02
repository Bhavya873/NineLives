// The drawn car (SPEC §11.4): the licensed model (assets/car/model/) fitted to the size in the
// car's URDF, and that URDF's collision shape, drawn until the model has loaded or if it
// cannot be. Both come as a body in the car's frame (+X forward, +Y up, +Z right, origin at
// the centre of mass) and one group per wheel, centred on its hub, that takes the
// simulator's wheel pose.
import { Box3, BoxGeometry, CylinderGeometry, Group, Mesh, type Object3D, Vector3 } from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';

import type { Urdf } from '../shared/urdf.ts';
import { type CarDetail, type CarRole, carMaterials } from './car-mesh.ts';

/** What the drawing needs of the car's config, in m, in the car's frame. */
export interface CarSize {
  /** The collision boxes of the chassis. */
  boxes: { centreM: [number, number, number]; sizeM: [number, number, number] }[];
  /** In the simulator's order: front left, front right, rear left, rear right. */
  wheels: { xM: number; zM: number; radiusM: number; widthM: number }[];
}

/** One car to draw or to copy; `wheels` are in the simulator's order. */
export interface CarParts {
  body: Group;
  wheels: Group[];
}

/** The wheels as the URDF names them, in the simulator's order. */
const WHEEL_NAMES = ['fl', 'fr', 'rl', 'rr'];

/** Reads the drawn car's size from its URDF (+Z up, +Y left). */
export function readCarSize(urdf: Urdf): CarSize {
  const chassis = urdf.links.get('chassis') ?? [];
  if (chassis.length === 0) throw new Error('The URDF has no collision shape on its chassis');
  const boxes = chassis.map((shape) => {
    if (shape.kind !== 'box' || shape.origin.rpy.some((angle) => angle !== 0)) {
      throw new Error('The car is drawn from unturned chassis boxes, and the URDF has another');
    }
    const [x, y, z] = shape.origin.xyz;
    const [sizeX, sizeY, sizeZ] = shape.size;
    return {
      centreM: [x, z, -y] as [number, number, number],
      sizeM: [sizeX, sizeZ, sizeY] as [number, number, number],
    };
  });
  const wheels = WHEEL_NAMES.map((name) => {
    const hub = urdf.joints.find((joint) => joint.name === `suspension_${name}`);
    const [tyre] = urdf.links.get(`wheel_${name}`) ?? [];
    if (!hub || tyre?.kind !== 'cylinder') {
      throw new Error(`The URDF lacks the hub or the tyre of wheel ${name}`);
    }
    const [x, y] = hub.origin.xyz;
    return { xM: x, zM: -y, radiusM: tyre.radius, widthM: tyre.length };
  });
  return { boxes, wheels };
}

/** The box around the whole collision shape. */
export function collisionBounds(size: CarSize): Box3 {
  const bounds = new Box3();
  for (const { centreM, sizeM } of size.boxes) {
    const box = new Box3().setFromCenterAndSize(new Vector3(...centreM), new Vector3(...sizeM));
    bounds.union(box);
  }
  return bounds;
}

/** The collision shape itself: its boxes in paint and its wheels as plain tyres. */
export function simpleCar(size: CarSize, detail: CarDetail): CarParts {
  const { paint, tyre } = carMaterials(detail);
  const body = new Group();
  for (const { centreM, sizeM } of size.boxes) {
    const box = new Mesh(new BoxGeometry(...sizeM), paint);
    box.position.set(...centreM);
    box.name = 'paint';
    box.castShadow = true;
    body.add(box);
  }
  const wheels = size.wheels.map(({ radiusM, widthM }) => {
    // Cylinders stand along Y in three.js; the axle is Z.
    const geometry = new CylinderGeometry(radiusM, radiusM, widthM, 16).rotateX(Math.PI / 2);
    const mesh = new Mesh(geometry, tyre);
    mesh.name = 'tyre';
    mesh.castShadow = true;
    return new Group().add(mesh);
  });
  return { body, wheels };
}

/** Frees a simple shape's geometry once the model has taken its place. Its materials are the
 * shared ones, which stay. */
export function disposeSimpleCar({ body, wheels }: CarParts): void {
  for (const part of [body, ...wheels]) {
    part.traverse((object) => {
      if (object instanceof Mesh) object.geometry.dispose();
    });
  }
}

/**
 * Fits the loaded model (scripts/build-car-model.mjs: a `body` node and four wheel nodes at
 * their hubs) to `size`, leaving `model` as it was. The body keeps its shape: one scale
 * gives it the collision shape's length, its wheel arches sit over the middle of the axles
 * and its roof at the collision roof. Only the wheels are scaled apart, to the tyre's radius
 * and width, and they go where the simulator puts them.
 */
export function fitCarModel(model: Object3D, size: CarSize, detail: CarDetail): CarParts {
  const modelBody = model.getObjectByName('body');
  const modelWheels = model.children.filter((child) => child !== modelBody);
  if (!modelBody || modelWheels.length !== size.wheels.length) {
    throw new Error('The car model needs a body and one node for each wheel');
  }
  const bounds = collisionBounds(size);
  const modelBounds = new Box3().setFromObject(modelBody);
  const scale = (bounds.max.x - bounds.min.x) / (modelBounds.max.x - modelBounds.min.x);
  const axleMiddleM = mean(size.wheels.map((wheel) => wheel.xM));
  const archMiddleM = mean(modelWheels.map((wheel) => wheel.position.x));

  const shell = dressed(modelBody, detail);
  shell.scale.setScalar(scale);
  shell.position.set(
    axleMiddleM - scale * archMiddleM,
    bounds.max.y - scale * modelBounds.max.y,
    0,
  );

  const wheels = size.wheels.map((wheel) => {
    // The model's wheel in the same corner, whatever it is called.
    const found = modelWheels.find(
      (node) =>
        Math.sign(node.position.x - archMiddleM) === Math.sign(wheel.xM - axleMiddleM) &&
        Math.sign(node.position.z) === Math.sign(wheel.zM),
    );
    if (!found) throw new Error('The car model has no wheel for one of the corners');
    const node = dressed(found, detail);
    node.position.set(0, 0, 0);
    const tyre = node.getObjectByName('tyre');
    if (!tyre) throw new Error('A wheel of the car model has no tyre');
    const tyreSize = new Box3().setFromObject(tyre).getSize(new Vector3());
    const radial = (2 * wheel.radiusM) / Math.max(tyreSize.x, tyreSize.y);
    node.scale.set(radial, radial, wheel.widthM / tyreSize.z);
    return new Group().add(node);
  });
  return { body: new Group().add(shell), wheels };
}

/** A copy of `part` whose meshes take the material of their role and cast shadows. The
 * geometry is shared with the model. */
function dressed(part: Object3D, detail: CarDetail): Object3D {
  const materials = carMaterials(detail);
  const copy = part.clone();
  copy.traverse((object) => {
    if (!(object instanceof Mesh)) return;
    const role = (object.material as { name: string }).name;
    if (!Object.hasOwn(materials, role)) {
      throw new Error(`The car model has a part of unknown role "${role}"`);
    }
    object.material = materials[role as CarRole];
    object.name = role;
    object.castShadow = true;
  });
  return copy;
}

function mean(values: number[]): number {
  return values.reduce((sum, value) => sum + value, 0) / values.length;
}

/** The model files already asked for, so that each is fetched and parsed once. */
const models = new Map<string, Promise<Object3D>>();

async function fetchModel(url: string): Promise<Object3D> {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url} answered ${response.status}`);
  const gltf = await new GLTFLoader().parseAsync(await response.arrayBuffer(), '');
  return gltf.scene;
}

/**
 * Loads the model at `url` and fits it to `size`. If that fails, says so once in the console
 * and resolves to null: the caller keeps showing the simple shape, and may ask again.
 */
export async function loadCarModel(
  url: string,
  detail: CarDetail,
  size: CarSize,
): Promise<CarParts | null> {
  const model = models.get(url) ?? fetchModel(url);
  models.set(url, model);
  try {
    return fitCarModel(await model, size, detail);
  } catch (error) {
    models.delete(url);
    console.error('Nine Lives: the car model did not load, so its collision shape shows.', error);
    return null;
  }
}

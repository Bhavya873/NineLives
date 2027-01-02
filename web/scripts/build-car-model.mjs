// Makes the two car files the pages load (public/car/) from the untouched original in
// assets/car/model/, which stays out of the web build:
//
//   node scripts/build-car-model.mjs
//
// The parts are turned into the car's body frame (+X forward, +Y up, +Z right), merged by
// material and simplified. One wheel, about its own centre, serves all four corners:
// the original's differ by a few cm, each is scaled to the config's tyre anyway, and a
// shared shape lets the crowd view draw every wheel in one call a part. Materials carry only
// a role name; the pages give each role its material (src/render/car-model.ts). Sizes stay
// the model's own: the pages fit them to the car's config as they load it.
import { Buffer } from 'node:buffer';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import {
  Box3,
  BufferAttribute,
  BufferGeometry,
  Group,
  Matrix4,
  Mesh,
  MeshStandardMaterial,
  Scene,
  Vector3,
} from 'three';
import { GLTFExporter } from 'three/examples/jsm/exporters/GLTFExporter.js';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { MeshoptSimplifier } from 'three/examples/jsm/libs/meshopt_simplifier.module.js';
import { mergeGeometries, mergeVertices } from 'three/examples/jsm/utils/BufferGeometryUtils.js';

const ORIGINAL = new URL('../../assets/car/model/car.glb', import.meta.url);
const OUTPUT_DIR = new URL('../public/car/', import.meta.url);

/** The role of each material of the original. */
const ROLES = {
  Wedge_Paint: 'paint',
  Glass_DarkTint: 'glass',
  Trim_Black: 'trim',
  Carbon_Dark: 'trim',
  Light_White: 'headlight',
  Light_Red: 'taillight',
  Metal_Brushed: 'rim',
  Tyre_Rubber: 'tyre',
};
const WHEEL_ROLES = new Set(['rim', 'tyre']);
const WHEEL_NAMES = ['front_left', 'front_right', 'rear_left', 'rear_right'].map(
  (corner) => `wheel_${corner}`,
);
/** The wheel the four are copies of; it is on the right, so the left ones are turned. */
const KEPT_WHEEL = 'wheel_front_right';
const LAMP_ROLES = new Set(['headlight', 'taillight']);
/**
 * The original's meshes that face inwards. It hides this by drawing every face from both
 * sides; the pages draw fronts only, so these are turned around.
 */
const INSIDE_OUT = /^Wedge_(Wheel_[FR][LR]_Tyre|SideWindow(_Seal)?_R)$/;

/**
 * How far a simplified surface may stray from the original, in m. The light lamps are
 * thin strips that vanish at the body's error. The light car is drawn flat shaded, so it
 * needs no normals, and without them far more corners can be joined.
 */
export const DETAILS = {
  full: { errorM: 0.001, lampErrorM: 0.001, normals: true, weldM: 1e-4 },
  light: { errorM: 0.005, lampErrorM: 0.003, normals: false, weldM: 1e-3 },
};

/** The original's axes (+Y up, +Z to the nose) turned into the car's body frame. */
const TO_BODY_FRAME = new Matrix4().makeRotationY(Math.PI / 2);

/** GLTFExporter reads its buffers with the browser's FileReader, which Node lacks. */
globalThis.FileReader ??= class {
  readAsArrayBuffer(blob) {
    void blob.arrayBuffer().then((buffer) => {
      this.result = buffer;
      this.onloadend();
    });
  }
};

/** The bytes of one version (`full` or `light`) of the car, as a binary glTF. */
export async function buildCarModel(detail) {
  const settings = DETAILS[detail];
  if (!settings) throw new Error(`No car detail "${detail}": use full or light`);
  await MeshoptSimplifier.ready;
  const parts = await readParts(settings.normals);
  const scene = new Scene();
  scene.add(buildPart('body', parts.get('body'), settings), ...buildWheels(parts, settings));
  const glb = await new GLTFExporter().parseAsync(scene, { binary: true });
  return Buffer.from(glb);
}

/** The original's meshes in the body frame, grouped into the body and four wheels. */
async function readParts(normals) {
  const bytes = readFileSync(ORIGINAL);
  const { scene } = await new GLTFLoader().parseAsync(new Uint8Array(bytes).buffer, '');
  scene.updateMatrixWorld(true);
  const parts = new Map([['body', []]]);
  scene.traverse((object) => {
    if (!(object instanceof Mesh)) return;
    const role = ROLES[object.material.name];
    if (!role) throw new Error(`The model has an unknown material: ${object.material.name}`);
    const geometry = object.geometry.clone().applyMatrix4(object.matrixWorld);
    geometry.applyMatrix4(TO_BODY_FRAME);
    if (INSIDE_OUT.test(object.name)) turnAround(geometry);
    for (const attribute of Object.keys(geometry.attributes)) {
      if (attribute !== 'position' && !(normals && attribute === 'normal')) {
        geometry.deleteAttribute(attribute);
      }
    }
    // The original names its left wheels right and the other way round: go by position.
    const name = WHEEL_ROLES.has(role) ? wheelName(geometry) : 'body';
    parts.set(name, [...(parts.get(name) ?? []), { role, geometry }]);
  });
  return parts;
}

/** Makes the back of an indexed surface its front. */
function turnAround(geometry) {
  const corners = geometry.index.array;
  for (let first = 0; first < corners.length; first += 3) {
    [corners[first + 1], corners[first + 2]] = [corners[first + 2], corners[first + 1]];
  }
  const { normal } = geometry.attributes;
  for (let vertex = 0; vertex < normal.count; vertex += 1) {
    normal.setXYZ(vertex, -normal.getX(vertex), -normal.getY(vertex), -normal.getZ(vertex));
  }
}

function wheelName(geometry) {
  geometry.computeBoundingBox();
  const centre = geometry.boundingBox.getCenter(new Vector3());
  return `wheel_${centre.x > 0 ? 'front' : 'rear'}_${centre.z < 0 ? 'left' : 'right'}`;
}

/** Four wheels sharing one shape, each at the tyre's centre of the original's wheel. */
function buildWheels(parts, settings) {
  const kept = parts.get(KEPT_WHEEL);
  const toCentre = tyreCentre(kept).negate();
  for (const { geometry } of kept) geometry.translate(...toCentre);
  const shape = buildPart(KEPT_WHEEL, kept, settings);
  return WHEEL_NAMES.map((name) => {
    const wheel = shape.clone();
    wheel.name = name;
    wheel.position.copy(
      name === KEPT_WHEEL ? toCentre.clone().negate() : tyreCentre(parts.get(name)),
    );
    wheel.rotation.y = name.endsWith('left') ? Math.PI : 0;
    return wheel;
  });
}

function tyreCentre(pieces) {
  const tyre = new Box3();
  for (const { role, geometry } of pieces) {
    if (role === 'tyre')
      tyre.union(new Box3().setFromBufferAttribute(geometry.attributes.position));
  }
  return tyre.getCenter(new Vector3());
}

/** One node with a mesh per role. */
function buildPart(name, pieces, settings) {
  const part = new Group();
  part.name = name;
  for (const role of new Set(Object.values(ROLES))) {
    const geometries = pieces.filter((piece) => piece.role === role).map((piece) => piece.geometry);
    if (geometries.length === 0) continue;
    const errorM = LAMP_ROLES.has(role) ? settings.lampErrorM : settings.errorM;
    const material = new MeshStandardMaterial({ name: role });
    part.add(new Mesh(simplify(geometries, settings.weldM, errorM), material));
  }
  return part;
}

/** Merges geometries and removes the triangles that change the surface by under `errorM`. */
function simplify(geometries, weldM, errorM) {
  const merged = mergeGeometries(geometries);
  if (!merged) throw new Error('The model parts could not be merged (mismatched attributes)');
  const welded = mergeVertices(merged, weldM);
  const [indices] = MeshoptSimplifier.simplify(
    new Uint32Array(welded.index.array),
    welded.attributes.position.array,
    3,
    0,
    errorM,
    ['ErrorAbsolute', 'Prune'],
  );
  return compact(welded, indices);
}

/** The geometry of `indices` alone, without the vertices no triangle uses any more. */
function compact(source, indices) {
  const used = [...new Set(indices)];
  const newIndex = new Map(used.map((old, index) => [old, index]));
  const geometry = new BufferGeometry();
  for (const [name, attribute] of Object.entries(source.attributes)) {
    const values = new Float32Array(used.length * attribute.itemSize);
    used.forEach((old, index) => {
      for (let item = 0; item < attribute.itemSize; item += 1) {
        values[index * attribute.itemSize + item] =
          attribute.array[old * attribute.itemSize + item];
      }
    });
    geometry.setAttribute(name, new BufferAttribute(values, attribute.itemSize));
  }
  const Indices = used.length > 0x10000 ? Uint32Array : Uint16Array;
  geometry.setIndex(
    new BufferAttribute(
      Indices.from(indices, (old) => newIndex.get(old)),
      1,
    ),
  );
  return geometry;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  mkdirSync(OUTPUT_DIR, { recursive: true });
  for (const detail of Object.keys(DETAILS)) {
    const glb = await buildCarModel(detail);
    writeFileSync(new URL(`${detail}.glb`, OUTPUT_DIR), glb);
    console.log(`public/car/${detail}.glb: ${glb.length} bytes`);
  }
}

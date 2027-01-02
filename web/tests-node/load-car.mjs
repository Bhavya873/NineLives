// The car's size and its model as the pages load them, read from disk for the Node tests and
// scripts/measure-car-fit.mjs.
import { readFileSync } from 'node:fs';

import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';

import { readCarSize } from '../src/render/car-model.ts';
import { readUrdf } from '../src/shared/urdf.ts';
import { parseXml } from './parse-xml.mjs';

const read = (path) => readFileSync(new URL(`../../${path}`, import.meta.url));

/** A URDF of assets/car/, read. */
export function carUrdf(name = 'car') {
  return readUrdf(parseXml(read(`assets/car/${name}.urdf`).toString('utf8')));
}

/** The drawn size in a URDF of assets/car/. */
export function carSize(name = 'car') {
  return readCarSize(carUrdf(name));
}

/** The loaded scene of public/car/<detail>.glb. */
export async function carScene(detail) {
  const bytes = new Uint8Array(read(`web/public/car/${detail}.glb`));
  const { scene } = await new GLTFLoader().parseAsync(bytes.buffer, '');
  return scene;
}

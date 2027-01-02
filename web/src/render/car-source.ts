// What the pages draw as the car: its size from the URDF of the car the game flies, the
// detail a device gets, and where the model files are. Browser only (the Node tests give
// car-model.ts these themselves).
import carUrdf from '../../../assets/car/car.urdf?raw';

import { parseUrdf } from '../shared/urdf.ts';
import type { CarDetail } from './car-mesh.ts';
import { type CarParts, type CarSize, loadCarModel, readCarSize } from './car-model.ts';

/** The size of the car the game flies. */
export function gameCarSize(): CarSize {
  return readCarSize(parseUrdf(carUrdf));
}

/**
 * The detail of the game's one car. A touch-first device (a phone or tablet) counts as a
 * slow one: a page cannot tell how fast a phone is before drawing on it.
 */
export function gameCarDetail(): CarDetail {
  return window.matchMedia('(pointer: coarse)').matches ? 'light' : 'full';
}

/** The car model of one detail, fitted to `size`; null if it did not load. */
export function loadCar(detail: CarDetail, size: CarSize): Promise<CarParts | null> {
  return loadCarModel(`${import.meta.env.BASE_URL}car/${detail}.glb`, detail, size);
}

// Where each thruster shows on the car (SPEC §11.4): a small dark port at the nozzle's own
// place, from the car's config, with its outer face where the gas leaves. The config may put
// a nozzle clear of the drawn body; such a port gets one plain strut to it. Rendering only.
import { CylinderGeometry, Mesh, MeshStandardMaterial, type Object3D, Vector3 } from 'three';

import type { NozzlePlace } from '../wasm-bridge/nozzle-layout.ts';
import { nearestPoint, surfaceTriangles } from './surface.ts';

/** Rim radius of the lift and tail ports, in metres. */
const PORT_RADIUS_M = 0.06;
/** Rim radius of the side ports. */
export const SIDE_PORT_RADIUS_M = 0.026;
/** How deep every port reaches against its exhaust, in metres. */
const PORT_DEPTH_M = 0.04;
const STRUT_RADIUS_M = 0.015;

/** Dark metal, so the ports read as openings. */
const portMaterial = new MeshStandardMaterial({
  color: 0x30353c,
  flatShading: true,
  metalness: 0.5,
  roughness: 0.4,
});

/** The way three.js cylinders point before they are turned. */
const CYLINDER_AXIS = new Vector3(0, 1, 0);

/** True for a nozzle whose gas leaves across the car. */
export function isSideNozzle(place: NozzlePlace): boolean {
  const [exhaustX, exhaustY, exhaustZ] = place.exhaust.map(Math.abs) as [number, number, number];
  return exhaustZ >= exhaustY && exhaustZ >= exhaustX;
}

/** A cylinder of `radiusM` from `from` to `to`. */
function rod(radiusM: number, from: Vector3, to: Vector3): Mesh {
  const along = to.clone().sub(from);
  const mesh = new Mesh(new CylinderGeometry(radiusM, radiusM, along.length(), 10), portMaterial);
  mesh.position.copy(from).addScaledVector(along, 0.5);
  mesh.quaternion.setFromUnitVectors(CYLINDER_AXIS, along.normalize());
  return mesh;
}

/** The middle of a port's inner face. */
function innerFace(place: NozzlePlace): Vector3 {
  const exhaust = new Vector3().fromArray(place.exhaust);
  return new Vector3().fromArray(place.positionM).addScaledVector(exhaust, -PORT_DEPTH_M);
}

/** The port of one nozzle. */
export function buildNozzlePort(place: NozzlePlace): Mesh {
  const radiusM = isSideNozzle(place) ? SIDE_PORT_RADIUS_M : PORT_RADIUS_M;
  return rod(radiusM, innerFace(place), new Vector3().fromArray(place.positionM));
}

/** A strut from each port that stands further from `body` than its own depth to the nearest
 * point of it. */
export function buildNozzleStruts(body: Object3D, places: NozzlePlace[]): Mesh[] {
  const surface = surfaceTriangles(body);
  return places.flatMap((place) => {
    const from = innerFace(place);
    const to = nearestPoint(surface, from);
    return from.distanceTo(to) > PORT_DEPTH_M ? [rod(STRUT_RADIUS_M, from, to)] : [];
  });
}

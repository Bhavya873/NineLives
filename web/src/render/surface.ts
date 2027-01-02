// The surface of a drawn object as triangles, and the point of it nearest to another point:
// where a nozzle's strut meets the body, and how far the body is from the collision shape
// (scripts/measure-car-fit.mjs).
import { Mesh, type Object3D, Triangle, Vector3 } from 'three';

/** Every triangle of `object`'s meshes, in the frame `object` itself is placed in. */
export function surfaceTriangles(object: Object3D): Triangle[] {
  // A copy without a parent, so that only the object's own transforms apply.
  const detached = object.clone();
  detached.updateMatrixWorld(true);
  const triangles: Triangle[] = [];
  detached.traverse((child) => {
    if (!(child instanceof Mesh)) return;
    const geometry = child.geometry.index ? child.geometry.toNonIndexed() : child.geometry;
    const positions = geometry.getAttribute('position');
    const corner = (index: number) =>
      new Vector3().fromBufferAttribute(positions, index).applyMatrix4(child.matrixWorld);
    for (let first = 0; first < positions.count; first += 3) {
      triangles.push(new Triangle(corner(first), corner(first + 1), corner(first + 2)));
    }
  });
  return triangles;
}

/** The point of `triangles` nearest to `point`. */
export function nearestPoint(triangles: Triangle[], point: Vector3): Vector3 {
  const nearest = new Vector3();
  const candidate = new Vector3();
  let nearestSquaredM = Infinity;
  for (const triangle of triangles) {
    triangle.closestPointToPoint(point, candidate);
    const squaredM = candidate.distanceToSquared(point);
    if (squaredM < nearestSquaredM) {
      nearestSquaredM = squaredM;
      nearest.copy(candidate);
    }
  }
  return nearest;
}

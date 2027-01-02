// Which meshes of a car the views with many cars can draw with one instanced mesh.
import { type Material, type Matrix4, Mesh, type Object3D } from 'three';

/** A mesh where a car body or wheel has it. `copy` numbers it among the `copies` on one car
 * that share `shared`. */
export interface Placement<Shared> {
  shared: Shared;
  /** The mesh's own transform inside its car body or wheel. */
  local: Matrix4;
  copy: number;
  copies: number;
}

/**
 * For each template (the car body, then each wheel), a placement for every mesh in it.
 * Meshes of one geometry and material share what `create` makes for them, so four wheels of
 * one shape cost the draw calls of one.
 */
export function placeParts<Shared>(
  templates: Object3D[],
  create: (mesh: Mesh, copies: number) => Shared,
): Placement<Shared>[][] {
  const meshes = templates.map(meshesOf);
  const copies = new Map<string, number>();
  for (const mesh of meshes.flat()) {
    copies.set(keyOf(mesh), (copies.get(keyOf(mesh)) ?? 0) + 1);
  }
  const made = new Map<string, { shared: Shared; placed: number }>();
  return meshes.map((list) =>
    list.map((mesh) => {
      const key = keyOf(mesh);
      const count = copies.get(key) ?? 1;
      const entry = made.get(key) ?? { shared: create(mesh, count), placed: 0 };
      made.set(key, entry);
      const copy = entry.placed;
      entry.placed += 1;
      return { shared: entry.shared, local: mesh.matrixWorld.clone(), copy, copies: count };
    }),
  );
}

function keyOf(mesh: Mesh): string {
  return `${mesh.geometry.uuid} ${(mesh.material as Material).uuid}`;
}

function meshesOf(template: Object3D): Mesh[] {
  template.updateMatrixWorld(true);
  const meshes: Mesh[] = [];
  template.traverse((object) => {
    if (object instanceof Mesh) {
      meshes.push(object);
    }
  });
  return meshes;
}

// Draws a course (SPEC §7.11, §11.4) from the shape list `Game.load_course` returns:
// the same shapes the sim built its colliders from, so what you see is what you hit.
// Plain, flat-shaded surfaces like a physics test arena, with paint on them
// (course-paint.ts); three.js objects only.
import {
  BoxGeometry,
  BufferGeometry,
  Color,
  DoubleSide,
  Float32BufferAttribute,
  Group,
  Material,
  Mesh,
  MeshStandardMaterial,
  type Object3D,
  PlaneGeometry,
  type Scene,
  Vector3,
} from 'three';
import { ConvexGeometry } from 'three/examples/jsm/geometries/ConvexGeometry.js';

import { buildMarkings, poseMatrix } from './course-paint.ts';
import { groundMaterial, isGroundMaterial, mapByMetres } from './ground.ts';
import { readLoft } from './ramp-loft.ts';
import {
  type VehiclePlacement,
  buildVehicleMaterial,
  buildVehicleMeshes,
  isParkedCarBox,
} from './vehicle-model.ts';

/** What a shape is for, as `nl_rules::course_build::Surface` names it. */
type Surface =
  | 'floor'
  | 'ramp'
  | 'obstacle'
  | 'landing_pad'
  | 'kick_plate'
  | 'slippery_patch'
  | 'checkpoint'
  | 'finish';

/** One shape as the wasm `Game.load_course` JSON gives it. */
export interface CourseShape {
  /** Index of the course file's piece it belongs to; null for the floor. */
  piece: number | null;
  surface: Surface;
  geometry:
    | { box: { half_extents_m: number[] } }
    | { hull: { points_m: number[][] } }
    | { mesh: { points_m: number[][]; triangles: number[][] } };
  pose: { position_m: number[]; rotation_xyzw: number[] };
  solid: boolean;
}

/** A ramp is concrete: light on the face a car drives on, darker on its sides. */
const RAMP_TOP_COLOUR = '#b9bab6';
const RAMP_SIDE_COLOUR = '#6d7176';

/** Plain colours of the other surfaces (SPEC §11.4); markings are see-through. */
const SURFACE_LOOK: Record<
  Exclude<Surface, 'floor' | 'ramp'>,
  { color: string; opacity: number }
> = {
  obstacle: { color: '#485468', opacity: 1 },
  landing_pad: { color: '#7f8f4a', opacity: 0.85 },
  kick_plate: { color: '#e0542f', opacity: 0.8 },
  slippery_patch: { color: '#9fd3e6', opacity: 0.7 },
  checkpoint: { color: '#ece3cd', opacity: 0.8 },
  finish: { color: '#ffffff', opacity: 0.9 },
};

/** A see-through banner above each checkpoint and finish line, so they show from afar. */
const GATE_HEIGHT_M = 4;
const GATE_OPACITY = 0.18;

/**
 * Builds every shape of a course into one group, ready to add to the scene. With the
 * course file's JSON (`courseJson`), only the shapes of `car_row` pieces become vehicles;
 * without it a box with a parked car's footprint does. Walls and bumps stay plain.
 */
export function buildCourseView(shapesJson: string, courseJson?: string): Group {
  const shapes = JSON.parse(shapesJson) as CourseShape[];
  const pieceTypes = courseJson === undefined ? null : readPieceTypes(courseJson);
  // One material per look, shared by every mesh that has it.
  const materials = new Map<string, Material>();
  const group = new Group();
  const vehicles: VehiclePlacement[] = [];
  for (const shape of shapes) {
    const vehicle = vehicleOf(shape, pieceTypes);
    if (vehicle) {
      vehicles.push(vehicle);
      continue;
    }
    const mesh = buildShapeMesh(shape, materials);
    group.add(mesh);
    if (shape.surface === 'checkpoint' || shape.surface === 'finish') {
      group.add(buildGate(shape, mesh, materials));
    }
  }
  if (vehicles.length > 0) {
    group.add(...buildVehicleMeshes(vehicles, buildVehicleMaterial()));
  }
  const markings = buildMarkings(shapes, courseJson);
  if (markings) {
    group.add(markings);
  }
  return group;
}

/** The `type` of each piece of a course file, in order. */
export function readPieceTypes(courseJson: string): string[] {
  const course = JSON.parse(courseJson) as { pieces: { type: string }[] };
  return course.pieces.map((piece) => piece.type);
}

/** The vehicle a shape stands for, or null if it is drawn as a plain shape. */
function vehicleOf(shape: CourseShape, pieceTypes: string[] | null): VehiclePlacement | null {
  if (shape.surface !== 'obstacle' || !('box' in shape.geometry)) {
    return null;
  }
  const isCar =
    pieceTypes === null
      ? isParkedCarBox(shape.geometry.box.half_extents_m)
      : shape.piece !== null && pieceTypes[shape.piece] === 'car_row';
  if (!isCar) {
    return null;
  }
  return {
    heightM: 2 * (shape.geometry.box.half_extents_m[1] ?? 0),
    matrix: poseMatrix(shape),
  };
}

/** The material stored under `key`, built by `build` the first time it is asked for. */
function sharedMaterial(
  materials: Map<string, Material>,
  key: string,
  build: () => Material,
): Material {
  let material = materials.get(key);
  if (!material) {
    material = build();
    materials.set(key, material);
  }
  return material;
}

/**
 * Replaces the course drawn in `scene`: removes and frees `current` (if any) and draws
 * the course in `shapesJson` (none for null). The arena's endless `ground` shows only
 * while no course is up, since a course brings its own floor with holes at its gaps.
 * Returns the new course group, or null.
 */
export function swapCourseView(
  scene: Scene,
  ground: Object3D,
  current: Group | null,
  shapesJson: string | null,
  courseJson?: string,
): Group | null {
  if (current) {
    scene.remove(current);
    disposeCourseView(current);
  }
  const next = shapesJson === null ? null : buildCourseView(shapesJson, courseJson);
  if (next) {
    scene.add(next);
  }
  ground.visible = next === null;
  return next;
}

/** Frees the GPU memory of a course built by `buildCourseView`, except the ground material,
 * which outlives every course. Disposing a material twice is harmless. */
export function disposeCourseView(group: Group): void {
  group.traverse((object) => {
    if (object instanceof Mesh) {
      (object.geometry as BufferGeometry).dispose();
      const material = object.material as Material & { map?: { dispose(): void } | null };
      if (isGroundMaterial(material)) {
        return;
      }
      material.map?.dispose();
      material.dispose();
    }
  });
}

/** One shape as a mesh at its pose. */
function buildShapeMesh(shape: CourseShape, materials: Map<string, Material>): Mesh {
  const geometry = buildGeometry(shape);
  if (shape.surface === 'ramp') {
    colourRamp(geometry, shape);
  }
  const [x = 0, y = 0, z = 0] = shape.pose.position_m;
  const [qx = 0, qy = 0, qz = 0, qw = 1] = shape.pose.rotation_xyzw;
  // Floor boxes are the same concrete as the endless ground; floors are never rotated.
  const isGround = shape.surface === 'floor' && 'box' in shape.geometry;
  if (isGround) {
    mapByMetres(geometry, { x, y, z });
  }
  const mesh = new Mesh(geometry, isGround ? groundMaterial() : buildMaterial(shape, materials));
  mesh.position.set(x, y, z);
  mesh.quaternion.set(qx, qy, qz, qw);
  mesh.castShadow = shape.solid && shape.surface !== 'floor';
  mesh.receiveShadow = true;
  return mesh;
}

/** A box, a convex hull or a triangle mesh, in the shape's own frame. */
function buildGeometry(shape: CourseShape): BufferGeometry {
  if ('box' in shape.geometry) {
    const [hx = 0, hy = 0, hz = 0] = shape.geometry.box.half_extents_m;
    return new BoxGeometry(2 * hx, 2 * hy, 2 * hz);
  }
  if ('mesh' in shape.geometry) {
    return buildMeshGeometry(shape.geometry.mesh.points_m, shape.geometry.mesh.triangles);
  }
  const points = shape.geometry.hull.points_m.map(([x = 0, y = 0, z = 0]) => new Vector3(x, y, z));
  return new ConvexGeometry(points);
}

/**
 * A curved piece's closed mesh (ramps, kickers, halfpipe walls): the sim's triangles,
 * counter-clockwise from outside, with flat per-face normals for the low-poly look.
 */
function buildMeshGeometry(points: number[][], triangles: number[][]): BufferGeometry {
  const indexed = new BufferGeometry();
  indexed.setAttribute('position', new Float32BufferAttribute(points.flat(), 3));
  indexed.setIndex(triangles.flat());
  const geometry = indexed.toNonIndexed();
  indexed.dispose();
  geometry.computeVertexNormals();
  return geometry;
}

/** Gives a ramp's unindexed geometry the concrete of its driven face and its sides. */
function colourRamp(geometry: BufferGeometry, shape: CourseShape): void {
  const piece = `course piece ${shape.piece}`;
  if (!('mesh' in shape.geometry)) {
    throw new Error(`course-view.ts: ${piece} is a ramp without a mesh`);
  }
  const { driven } = readLoft(shape.geometry.mesh, piece);
  const top = new Color(RAMP_TOP_COLOUR);
  const side = new Color(RAMP_SIDE_COLOUR);
  const vertices = geometry.getAttribute('position').count;
  const colours = new Float32BufferAttribute(new Float32Array(3 * vertices), 3);
  for (let vertex = 0; vertex < vertices; vertex += 1) {
    const triangle = Math.floor(vertex / 3);
    const { r, g, b } = triangle >= driven.first && triangle < driven.end ? top : side;
    colours.setXYZ(vertex, r, g, b);
  }
  geometry.setAttribute('color', colours);
}

/** A plain flat-shaded material for every shape but a floor box. */
function buildMaterial(shape: CourseShape, materials: Map<string, Material>): Material {
  if (shape.surface === 'ramp') {
    return sharedMaterial(
      materials,
      'ramp',
      () => new MeshStandardMaterial({ vertexColors: true, flatShading: true, roughness: 0.8 }),
    );
  }
  const surface = shape.surface === 'floor' ? 'obstacle' : shape.surface;
  const look = SURFACE_LOOK[surface];
  return sharedMaterial(
    materials,
    surface,
    () =>
      new MeshStandardMaterial({
        color: look.color,
        flatShading: true,
        roughness: 0.8,
        transparent: look.opacity < 1,
        opacity: look.opacity,
      }),
  );
}

/** A see-through banner standing on a line, as wide as the line and `GATE_HEIGHT_M` tall. */
function buildGate(shape: CourseShape, line: Mesh, materials: Map<string, Material>): Mesh {
  const halfWidthM = 'box' in shape.geometry ? (shape.geometry.box.half_extents_m[2] ?? 0) : 0;
  const kind = shape.surface === 'finish' ? 'finish' : 'checkpoint';
  const material = sharedMaterial(
    materials,
    `${kind}-gate`,
    () =>
      new MeshStandardMaterial({
        color: SURFACE_LOOK[kind].color,
        transparent: true,
        opacity: GATE_OPACITY,
        side: DoubleSide,
        depthWrite: false,
      }),
  );
  const gate = new Mesh(new PlaneGeometry(2 * halfWidthM, GATE_HEIGHT_M), material);
  // The plane faces local +Z; turn it to face along the course (local +X).
  gate.position.copy(line.position);
  gate.quaternion.copy(line.quaternion);
  gate.rotateY(Math.PI / 2);
  gate.translateY(GATE_HEIGHT_M / 2);
  return gate;
}

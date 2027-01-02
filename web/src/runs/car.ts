// The recorded car as three.js objects, posed from a recording. Recordings and this scene
// use the repo's axes (+Y up, +Z right); the URDF inside the car is +Z up, +Y left.
import * as T from 'three';

import type { CarParts } from '../render/car-model.ts';
import type { Run } from './data.ts';
import { valuesAt } from './series.ts';
import type { Origin, Shape, Urdf } from '../shared/urdf.ts';

/** The nozzles, in the order of a recording's `thrust_n`. */
export const NOZZLES = [
  'L_FL',
  'L_FR',
  'L_RL',
  'L_RR',
  'S_FL',
  'S_RL',
  'S_FR',
  'S_RR',
  'B_L',
  'B_R',
] as const;
/** The wheels, in the order of a recording's suspension and spin. */
const WHEELS = ['fl', 'fr', 'rl', 'rr'] as const;
/** Drawing scales: how long a plume or a force arrow is for its force. */
export const PLUME_M_PER_N = 1 / 6000;
export const CONTACT_M_PER_N = 1 / 20000;

export interface CarLook {
  skin: T.Material;
  edge: T.Material;
  plume: T.Material;
}

export interface Car {
  group: T.Group;
  plumes: T.Mesh[];
  /** Moves the car to `step`, holding its last pose once its recording has ended. */
  pose(run: Run, step: number, wheelAngles: number[]): void;
  /** Puts `model` on the car, beside its collision shapes, and returns the switch between
   * the two. The shapes show until the switch is turned on. */
  addModel(model: CarParts): (on: boolean) => void;
}

function place(object: T.Object3D, { xyz, rpy }: Origin): void {
  object.position.set(...xyz);
  // URDF turns about fixed axes: roll, then pitch, then yaw.
  object.rotation.set(rpy[0], rpy[1], rpy[2], 'ZYX');
}

function shapeMesh(shape: Shape, look: CarLook): T.Mesh {
  const geometry =
    shape.kind === 'box'
      ? new T.BoxGeometry(...shape.size)
      : // A URDF cylinder lies along Z, three's along Y.
        new T.CylinderGeometry(shape.radius, shape.radius, shape.length, 24).rotateX(Math.PI / 2);
  const mesh = new T.Mesh(geometry, look.skin);
  mesh.add(new T.LineSegments(new T.EdgesGeometry(geometry, 25), look.edge));
  place(mesh, shape.origin);
  return mesh;
}

/** A cone from a nozzle frame's origin along its -X: the frame's +X is the push on the car. */
function plumeMesh(look: CarLook): T.Mesh {
  // Unit length from the origin along -X, narrow at the nozzle.
  const geometry = new T.ConeGeometry(0.11, 1, 12, 1, true).translate(0, -0.5, 0);
  geometry.rotateZ(-Math.PI / 2);
  return new T.Mesh(geometry, look.plume);
}

interface Mover {
  node: T.Object3D;
  axis: T.Vector3;
}

export function buildCar(urdf: Urdf, look: CarLook): Car {
  const links = new Map<string, T.Group>();
  const shapeMeshes = new Map<string, T.Mesh[]>();
  for (const [name, shapes] of urdf.links) {
    const link = new T.Group();
    link.name = name;
    const meshes = shapes.map((shape) => shapeMesh(shape, look));
    if (meshes.length > 0) link.add(...meshes);
    shapeMeshes.set(name, meshes);
    links.set(name, link);
  }
  const movers = new Map<string, Mover>();
  for (const joint of urdf.joints) {
    const parent = links.get(joint.parent);
    const child = links.get(joint.child);
    if (!parent || !child) throw new Error(`The URDF joint ${joint.name} names a missing link`);
    // The frame holds the joint's fixed origin, so the link inside moves from zero.
    const frame = new T.Group();
    place(frame, joint.origin);
    frame.add(child);
    parent.add(frame);
    movers.set(joint.name, { node: child, axis: new T.Vector3(...joint.axis) });
  }
  const mover = (name: string): Mover => {
    const found = movers.get(name);
    if (!found) throw new Error(`The URDF has no joint ${name}`);
    return found;
  };
  const chassis = links.get('chassis');
  if (!chassis) throw new Error('The URDF has no chassis link');
  const plumes = NOZZLES.map((name) => {
    const nozzle = links.get(name);
    if (!nozzle) throw new Error(`The URDF has no nozzle ${name}`);
    const plume = plumeMesh(look);
    nozzle.add(plume);
    return plume;
  });
  const slides = WHEELS.map((wheel) => mover(`suspension_${wheel}`));
  const spins = WHEELS.map((wheel) => mover(`spin_${wheel}`));
  const steers = WHEELS.slice(0, 2).map((wheel) => mover(`steering_${wheel}`));

  const body = new T.Group();
  body.rotation.x = -Math.PI / 2;
  body.add(chassis);
  const group = new T.Group();
  group.add(body);

  const addModel = (model: CarParts) => {
    // The recording's frame is the drawn car's, so the body goes straight on the car.
    group.add(model.body);
    WHEELS.forEach((wheel, i) => {
      // From the drawn car's frame (+Y up) to the URDF's (+Z up).
      model.wheels[i]!.rotation.x = Math.PI / 2;
      links.get(`wheel_${wheel}`)!.add(model.wheels[i]!);
    });
    const shapes = ['chassis', ...WHEELS.map((wheel) => `wheel_${wheel}`)].flatMap(
      (name) => shapeMeshes.get(name) ?? [],
    );
    const show = (on: boolean) => {
      for (const part of [model.body, ...model.wheels]) part.visible = on;
      for (const shape of shapes) shape.visible = !on;
    };
    show(false);
    return show;
  };

  return {
    group,
    plumes,
    addModel,
    pose(run, step, wheelAngles) {
      const at = Math.min(step, run.steps);
      group.position.fromArray(valuesAt(run, 'position_m', at)!);
      group.quaternion.fromArray(valuesAt(run, 'rotation_xyzw', at)!).normalize();
      // The last step has no recorded suspension, so the one before stays.
      const suspension = valuesAt(run, 'suspension_m', Math.min(at, run.steps - 1));
      slides.forEach(({ node, axis }, i) => {
        node.position.copy(axis).multiplyScalar(suspension?.[i] ?? 0);
      });
      const steering = valuesAt(run, 'steering_rad', at)![0]!;
      for (const { node, axis } of steers) node.quaternion.setFromAxisAngle(axis, steering);
      spins.forEach(({ node, axis }, i) => {
        node.quaternion.setFromAxisAngle(axis, wheelAngles[i]!);
      });
      const thrust = valuesAt(run, 'thrust_n', at)!;
      plumes.forEach((plume, i) => {
        // A run that has ended fires nothing.
        const newtons = step > run.steps ? 0 : thrust[i]!;
        plume.visible = newtons > 0;
        plume.scale.x = newtons * PLUME_M_PER_N;
      });
    },
  };
}

/** One arrow per recorded ground contact at `step`: from the contact point, along the force
 * on the car, as long as that force. */
export function contactArrows(run: Run, step: number, color: T.ColorRepresentation): T.Group {
  const group = new T.Group();
  const values = run.contacts[step - 1] ?? [];
  for (let i = 0; i < values.length; i += 6) {
    const at = new T.Vector3().fromArray(values, i);
    const force = new T.Vector3().fromArray(values, i + 3);
    const length = force.length() * CONTACT_M_PER_N;
    if (length === 0) continue;
    const head = Math.min(0.15, length / 2);
    group.add(new T.ArrowHelper(force.normalize(), at, length, color, head, head * 0.7));
  }
  return group;
}

// Measures how the drawn car differs from what the simulator flies, and writes
// results/car_model_fit.json. Needs `npm run wasm` first:
//
//   node scripts/measure-car-fit.mjs
//
// Both directions between the body and the collision shape of assets/car/car.urdf: how far
// the drawn body sticks out of the boxes, and how far the boxes reach past anything drawn.
// Every place over the limit is listed. Also how far each nozzle stands from the body, and
// how deep the body reaches into a steered or sprung tyre. Surfaces are sampled every
// SAMPLE_M, so a distance can be short by about half that.
import { writeFileSync } from 'node:fs';

import { Box3, Vector3 } from 'three';

import { collisionBounds, fitCarModel } from '../src/render/car-model.ts';
import { nearestPoint, surfaceTriangles } from '../src/render/surface.ts';
import { readNozzleLayout } from '../src/wasm-bridge/nozzle-layout.ts';
import { carScene, carSize, carUrdf } from '../tests-node/load-car.mjs';
import { newGame, tickMany } from '../tests-node/load-wasm.mjs';

const RESULT_FILE = new URL('../../results/car_model_fit.json', import.meta.url);
const LIMIT_M = 0.1;
const SAMPLE_M = 0.04;
const NOZZLES = ['L_FL', 'L_FR', 'L_RL', 'L_RR', 'S_FL', 'S_RL', 'S_FR', 'S_RR', 'B_L', 'B_R'];
/** The front wheels as the URDF names them, in the simulator's order. */
const FRONT_WHEELS = ['fl', 'fr'];

const round = (metres) => Math.round(metres * 100) / 100;
const point = (vector) => vector.toArray().map(round);

/** Points over `triangles`, no further apart than SAMPLE_M. */
function samples(triangles) {
  return triangles.flatMap(({ a, b, c }) => {
    const longestM = Math.max(a.distanceTo(b), b.distanceTo(c), c.distanceTo(a));
    const cuts = Math.max(1, Math.ceil(longestM / SAMPLE_M));
    const found = [];
    for (let i = 0; i <= cuts; i += 1) {
      for (let j = 0; i + j <= cuts; j += 1) {
        found.push(
          new Vector3()
            .addScaledVector(a, i / cuts)
            .addScaledVector(b, j / cuts)
            .addScaledVector(c, (cuts - i - j) / cuts),
        );
      }
    }
    return found;
  });
}

/** Points over the outer surface of the union of `boxes`. */
function outerSurface(boxes) {
  const found = [];
  for (const box of boxes) {
    for (const axis of ['x', 'y', 'z']) {
      const [u, v] = ['x', 'y', 'z'].filter((other) => other !== axis);
      for (const face of [box.min[axis], box.max[axis]]) {
        for (let s = box.min[u]; s <= box.max[u] + 1e-9; s += SAMPLE_M) {
          for (let t = box.min[v]; t <= box.max[v] + 1e-9; t += SAMPLE_M) {
            const at = new Vector3();
            at[axis] = face;
            at[u] = s;
            at[v] = t;
            const inner = boxes.some((other) => other !== box && strictlyInside(other, at));
            if (!inner) found.push(at);
          }
        }
      }
    }
  }
  return found;
}

const strictlyInside = (box, at) =>
  ['x', 'y', 'z'].every(
    (axis) => at[axis] > box.min[axis] + 1e-6 && at[axis] < box.max[axis] - 1e-6,
  );

function region(at) {
  const along = at.x > 1.4 ? 'nose' : at.x < -1.4 ? 'tail' : 'middle';
  const height = at.y > 0.25 ? 'top' : at.y < -0.2 ? 'bottom' : 'waist';
  const across = Math.abs(at.z) > 0.6 ? 'sides' : 'centre';
  return `${along}, ${height}, ${across}`;
}

/** The worst distance, and the worst of each region that is over the limit. */
function summary(found) {
  const over = new Map();
  let worst = { distance_m: 0 };
  for (const { at, distanceM } of found) {
    const entry = { distance_m: round(distanceM), at_m: point(at) };
    if (distanceM > worst.distance_m) worst = entry;
    if (distanceM <= LIMIT_M) continue;
    const key = region(at);
    if (distanceM > (over.get(key)?.distance_m ?? 0)) over.set(key, { where: key, ...entry });
  }
  return { worst, over_limit: [...over.values()].sort((a, b) => b.distance_m - a.distance_m) };
}

/** How deep `points` reach into a tyre at `hub`, steered by `steerRad` about the upright. */
function depthInTyre(points, hub, { radiusM, widthM }, steerRad) {
  const upright = new Vector3(0, 1, 0);
  return points.reduce((deepest, at) => {
    const local = at.clone().sub(hub).applyAxisAngle(upright, -steerRad);
    const depthM = Math.min(radiusM - Math.hypot(local.x, local.y), widthM / 2 - Math.abs(local.z));
    return Math.max(deepest, depthM);
  }, 0);
}

/** The URDF's `name` joint, which must say how far it moves. */
function limitedJoint(urdf, name) {
  const found = urdf.joints.find((joint) => joint.name === name);
  if (!found?.limit) throw new Error(`The URDF has no joint ${name} with a limit`);
  return found;
}

/** How far a front wheel steers each way, and the highest its spring lets the hub rise. */
function wheelTravel(urdf, name) {
  const steering = limitedJoint(urdf, `steering_${name}`).limit;
  const suspension = limitedJoint(urdf, `suspension_${name}`);
  return {
    steerRad: [steering.lower, 0, steering.upper],
    hubTopM: suspension.origin.xyz[2] + suspension.limit.upper,
  };
}

const urdf = carUrdf();
const size = carSize();
const scene = await carScene('full');
const car = fitCarModel(scene, size, 'full');
const body = surfaceTriangles(car.body);
const bodyPoints = samples(body);

const game = newGame();
game.set_controller('off');
tickMany(game, new Uint8Array(4), 240);
const chassis = game.chassis_pose();
const restWheels = game.wheel_poses();
const hubs = size.wheels.map((_, index) =>
  new Vector3().fromArray(restWheels, index * 7).sub(new Vector3().fromArray(chassis)),
);
const wheels = car.wheels.flatMap((wheel, index) => {
  wheel.position.copy(hubs[index]);
  return surfaceTriangles(wheel);
});

const boxes = size.boxes.map(({ centreM, sizeM }) =>
  new Box3().setFromCenterAndSize(new Vector3(...centreM), new Vector3(...sizeM)),
);
const stickingOut = bodyPoints.map((at) => ({
  at,
  distanceM: Math.min(...boxes.map((box) => box.distanceToPoint(at))),
}));
const drawn = [...body, ...wheels];
const notDrawn = outerSurface(boxes).map((at) => ({
  at,
  distanceM: at.distanceTo(nearestPoint(drawn, at)),
}));

const collision = collisionBounds(size);
const nozzles = readNozzleLayout(game.nozzle_layout()).map((place, index) => {
  const at = new Vector3().fromArray(place.positionM);
  return {
    nozzle: NOZZLES[index],
    at_m: point(at),
    to_drawn_body_m: round(at.distanceTo(nearestPoint(body, at))),
    inside_a_tyre: size.wheels.some(
      (wheel, corner) => depthInTyre([at], hubs[corner], wheel, 0) > 0,
    ),
  };
});

const tyres = FRONT_WHEELS.map((name, corner) => {
  const { steerRad, hubTopM } = wheelTravel(urdf, name);
  const hub = hubs[corner];
  const deepest = (at) =>
    round(
      Math.max(...steerRad.map((steer) => depthInTyre(bodyPoints, at, size.wheels[corner], steer))),
    );
  return {
    wheel: corner === 0 ? 'front left' : 'front right',
    at_rest_m: deepest(hub),
    sprung_m: deepest(hub.clone().setY(hubTopM)),
  };
});

const result = {
  generated_by: 'web/scripts/measure-car-fit.mjs',
  note: 'Body frame in m: +X forward, +Y up, +Z right, origin at the centre of mass. The drawn car is public/car/full.glb fitted to assets/car/car.urdf.',
  limit_m: LIMIT_M,
  sample_spacing_m: SAMPLE_M,
  fit: {
    scale: Math.round(car.body.children[0].scale.x * 1000) / 1000,
    wheel_arch_to_axle_m: scene.children
      .filter((node) => node.name !== 'body' && node.position.z < 0)
      .map((node) => {
        const drawnX =
          car.body.children[0].position.x + node.position.x * car.body.children[0].scale.x;
        const axle = size.wheels.find((wheel) => Math.sign(wheel.xM) === Math.sign(drawnX));
        return round(drawnX - axle.xM);
      }),
    collision_length_m: round(collision.max.x - collision.min.x),
  },
  body_outside_collision_shape: summary(stickingOut),
  collision_shape_beyond_anything_drawn: summary(notDrawn),
  nozzles,
  body_inside_front_tyre_at_full_lock: tyres,
};
writeFileSync(RESULT_FILE, `${JSON.stringify(result, null, 2)}\n`);
console.log(JSON.stringify(result, null, 2));

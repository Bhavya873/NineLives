// The licensed car model in the game (SPEC §11.4): fitted to the car's URDF, its wheels and
// nozzles where the simulator has them, the collision shape when it cannot load, files that
// rebuild from the untouched original, and its credit. Needs `npm run wasm` first. Plain Node.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import {
  Box3,
  DoubleSide,
  Group,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  Quaternion,
  Raycaster,
  Scene,
  Vector3,
} from 'three';

import { buildCarModel } from '../scripts/build-car-model.mjs';
import { carMaterials } from '../src/render/car-mesh.ts';
import {
  collisionBounds,
  disposeSimpleCar,
  fitCarModel,
  loadCarModel,
  simpleCar,
} from '../src/render/car-model.ts';
import { createFlames } from '../src/render/flames.ts';
import { buildNozzleStruts } from '../src/render/nozzle-ports.ts';
import { blendPose, FLOATS_PER_POSE, newBlendedPose } from '../src/render/pose-blend.ts';
import { nearestPoint, surfaceTriangles } from '../src/render/surface.ts';
import { createGridCars, SPACING_M, updateGridCars } from '../src/viewer/grid-cars.ts';
import { cellCentre } from '../src/viewer/grid-playback.ts';
import { readNozzleLayout } from '../src/wasm-bridge/nozzle-layout.ts';
import { carScene, carSize } from './load-car.mjs';
import { newGame, tickMany } from './load-wasm.mjs';

const TOLERANCE_M = 0.01;
const DETAILS = ['full', 'light'];

const read = (path) => readFileSync(new URL(`../../${path}`, import.meta.url));
const sha256 = (path) => createHash('sha256').update(read(path)).digest('hex');

const size = carSize();
const fitted = async (detail, carUrdf = size) =>
  fitCarModel(await carScene(detail), carUrdf, detail);

const boxOf = (object) => {
  // Its parents' transforms too, or a part is measured where its model had it.
  object.updateWorldMatrix(true, true);
  return new Box3().setFromObject(object);
};
const centreOf = (object) => boxOf(object).getCenter(new Vector3());

/** A game's car and wheel poses after `ticks` of `input`, from a car settled on the ground or dropped. */
function wheelPoses({ input = [0, 0, 0, 0], ticks, dropSeed }) {
  const game = newGame();
  game.set_controller('off');
  if (dropSeed === undefined) tickMany(game, new Uint8Array(4), 240);
  else game.drop_test(dropSeed);
  tickMany(game, new Uint8Array(input), ticks);
  return { wheels: game.wheel_poses(), chassis: game.chassis_pose() };
}

/** Each wheel's hub in the car's own frame. */
function hubsInCar({ wheels, chassis }) {
  const car = newBlendedPose();
  blendPose(chassis, chassis, 0, 1, car);
  return Array.from({ length: wheels.length / FLOATS_PER_POSE }, (_, index) =>
    new Vector3()
      .fromArray(wheels, index * FLOATS_PER_POSE)
      .sub(car.position)
      .applyQuaternion(car.rotation.clone().invert()),
  );
}

const STATES = {
  'at rest': { ticks: 0 },
  'steering while driving': { input: [127, 127, 0, 0], ticks: 240 },
  'hanging in the air': { ticks: 0, dropSeed: 1n },
  'sprung after landing': { ticks: 240, dropSeed: 1n },
};

test("each drawn wheel is centred on the simulator's wheel in every state", async () => {
  const rest = hubsInCar(wheelPoses(STATES['at rest']));
  const sprungM = [];
  for (const detail of DETAILS) {
    const { wheels } = await fitted(detail);
    for (const [name, state] of Object.entries(STATES)) {
      const poses = wheelPoses(state);
      const pose = newBlendedPose();
      wheels.forEach((wheel, index) => {
        blendPose(poses.wheels, poses.wheels, index, 1, pose);
        wheel.position.copy(pose.position);
        wheel.quaternion.copy(pose.rotation);
        const gapM = centreOf(wheel.getObjectByName('tyre')).distanceTo(pose.position);
        assert.ok(gapM < TOLERANCE_M, `${detail} wheel ${index} ${name}: ${gapM} m off`);
      });
      sprungM.push(...hubsInCar(poses).map((hub, index) => Math.abs(hub.y - rest[index].y)));
    }
  }
  // The states are not all alike: the springs moved the hubs, and the front wheels steered.
  assert.ok(Math.max(...sprungM) > 10 * TOLERANCE_M, 'no spring moved');
  const steered = wheelPoses(STATES['steering while driving']);
  const turn = (poses, index) =>
    new Quaternion().fromArray(poses.wheels, index * FLOATS_PER_POSE + 3);
  const chassis = new Quaternion().fromArray(steered.chassis, 3);
  const axle = new Vector3(0, 0, 1).applyQuaternion(chassis.invert().multiply(turn(steered, 0)));
  assert.ok(Math.abs(axle.x) > 0.3, 'the front wheel did not steer');
});

test('each corner takes the model wheel of that corner, hub cap outward', async () => {
  const rest = hubsInCar(wheelPoses(STATES['at rest']));
  const { wheels } = await fitted('full');

  wheels.forEach((wheel, index) => {
    assert.equal(Math.sign(rest[index].x), Math.sign(size.wheels[index].xM), 'front or rear');
    assert.equal(Math.sign(rest[index].z), Math.sign(size.wheels[index].zM), 'left or right');
    const cap = centreOf(wheel.getObjectByName('rim'));
    assert.equal(Math.sign(cap.z), Math.sign(size.wheels[index].zM), `wheel ${index} faces in`);
  });
});

test('the four wheels are one shape, so the crowd view draws them together', async () => {
  for (const detail of DETAILS) {
    const { wheels } = await fitted(detail);
    for (const part of ['tyre', 'rim']) {
      const shapes = new Set(wheels.map((wheel) => wheel.getObjectByName(part).geometry));
      assert.equal(shapes.size, 1, `${detail} ${part}`);
    }
  }
});

test('the crowd grid draws every wheel of every car on its mount, one mesh a part', async () => {
  const car = await fitted('light');
  const scene = new Scene();
  const mounts = size.wheels.map(({ xM, zM }) => [xM, -0.25, zM, 0, 0, 0, 1]);
  const level = [0, 1, 0, 0, 0, 0, 1];
  const drops = [{ poses: level, outcome: 'landed' }];
  const count = 3;

  const grid = createGridCars(scene, { drops, wheel_mounts: mounts }, count, car);
  updateGridCars(grid, 30, count, 0);

  const meshes = scene.children.filter((child) => child !== grid.pads);
  // One for each of the body's parts, then the tyres and the rims of all twelve wheels.
  assert.equal(meshes.length, car.body.children[0].children.length + 2);
  const tyres = meshes.find((mesh) => mesh.material === carMaterials('light').tyre);
  assert.equal(tyres.count, count * mounts.length);
  const at = new Matrix4();
  const drawn = Array.from({ length: tyres.count }, (_, index) => {
    tyres.getMatrixAt(index, at);
    return new Vector3().setFromMatrixPosition(at);
  });
  for (let index = 0; index < count; index += 1) {
    const [x, z] = cellCentre(index, count, count, SPACING_M);
    for (const [mountX, mountY, mountZ] of mounts) {
      const wanted = new Vector3(x + mountX, 1 + mountY, z + mountZ);
      const gapM = Math.min(...drawn.map((tyre) => tyre.distanceTo(wanted)));
      assert.ok(gapM < TOLERANCE_M, `car ${index}: no wheel within ${gapM} m of its mount`);
    }
  }
});

for (const urdf of ['car', 'car_reported']) {
  test(`the model takes the size of ${urdf}.urdf without being stretched`, async () => {
    const carUrdf = carSize(urdf);
    for (const detail of DETAILS) {
      const { body, wheels } = await fitted(detail, carUrdf);
      const drawn = boxOf(body);
      const collision = collisionBounds(carUrdf);

      assert.ok(Math.abs(drawn.max.y - collision.max.y) < 1e-3, 'roof');
      const lengthM = drawn.max.x - drawn.min.x;
      assert.ok(Math.abs(lengthM - (collision.max.x - collision.min.x)) < 1e-3, `${lengthM}`);
      const { scale } = body.children[0];
      assert.ok(scale.x === scale.y && scale.y === scale.z, 'one scale for the body');
      wheels.forEach((wheel, index) => {
        const tyre = boxOf(wheel.getObjectByName('tyre')).getSize(new Vector3());
        const { radiusM, widthM } = carUrdf.wheels[index];
        assert.ok(Math.abs(Math.max(tyre.x, tyre.y) - 2 * radiusM) < 1e-3, 'tyre diameter');
        assert.ok(Math.abs(tyre.z - widthM) < 1e-3, 'tyre width');
      });
    }
  });
}

test('fitting leaves the loaded model as it was, so it can be fitted again', async () => {
  const scene = await carScene('light');

  const first = boxOf(fitCarModel(scene, size, 'light').body);
  const again = boxOf(fitCarModel(scene, size, 'light').body);

  assert.deepEqual(again, first);
});

test('a model without its wheels, or with an unknown part, is refused', async () => {
  const noWheel = await carScene('light');
  noWheel.remove(noWheel.children.find((node) => node.name !== 'body'));
  assert.throws(() => fitCarModel(noWheel, size, 'light'), /one node for each wheel/);

  const unknown = await carScene('light');
  unknown.getObjectByProperty('isMesh', true).material = { name: 'chrome' };
  assert.throws(() => fitCarModel(unknown, size, 'light'), /unknown role "chrome"/);
});

test('each part takes the material of its role, glossy in the full car only', async () => {
  for (const detail of DETAILS) {
    const { body, wheels } = await fitted(detail);
    const roles = new Set();
    for (const part of [body, ...wheels]) {
      part.traverse((object) => {
        if (!(object instanceof Mesh)) return;
        roles.add(object.name);
        assert.equal(object.material, carMaterials(detail)[object.name]);
        assert.ok(object.castShadow);
      });
    }
    assert.deepEqual([...roles].sort(), Object.keys(carMaterials(detail)).sort());
  }
});

test("every nozzle port's face and flame are at the simulator's nozzle", () => {
  const places = readNozzleLayout(newGame().nozzle_layout());
  const carBody = new Group();
  const flames = createFlames(carBody, places);

  places.forEach((place, index) => {
    const nozzle = new Vector3().fromArray(place.positionM);
    const port = carBody.children[2 * index];
    const halfM = port.geometry.parameters.height / 2;
    const face = port.position
      .clone()
      .addScaledVector(new Vector3().fromArray(place.exhaust), halfM);
    assert.ok(face.distanceTo(nozzle) < TOLERANCE_M, `port ${index}`);
    assert.ok(flames[index].position.distanceTo(nozzle) < TOLERANCE_M, `flame ${index}`);
  });
});

test('a port that stands clear of the body has a strut from it to the body', async () => {
  const places = readNozzleLayout(newGame().nozzle_layout());
  const { body } = await fitted('full');
  const surface = surfaceTriangles(body);

  const struts = buildNozzleStruts(body, places);

  assert.ok(struts.length > 0, 'the side nozzles stand above the body');
  for (const strut of struts) {
    const along = new Vector3(0, strut.geometry.parameters.height / 2, 0).applyQuaternion(
      strut.quaternion,
    );
    const end = strut.position.clone().add(along);
    assert.ok(nearestPoint(surface, end).distanceTo(end) < 1e-4, 'the strut ends on the body');
  }
  // A port standing on the body needs none: this one is 4 cm deep, and sits on the roof.
  const onRoof = nearestPoint(surface, new Vector3(0, 2, 0));
  const standing = { positionM: [onRoof.x, onRoof.y + 0.039, onRoof.z], exhaust: [0, 1, 0] };
  assert.equal(buildNozzleStruts(body, [standing]).length, 0);
});

test('the simple shape is the collision boxes and wheels', () => {
  const { body, wheels } = simpleCar(size, 'light');

  // Geometry is kept in 32-bit floats.
  const drawn = boxOf(body);
  const collision = collisionBounds(size);
  assert.ok(drawn.min.distanceTo(collision.min) < 1e-6);
  assert.ok(drawn.max.distanceTo(collision.max) < 1e-6);
  assert.equal(wheels.length, 4);
  for (const mesh of body.children) assert.equal(mesh.material, carMaterials('light').paint);
});

for (const [what, answer] of [
  ['is missing', () => new globalThis.Response('not found', { status: 404 })],
  ['is not a model', () => new globalThis.Response('<!doctype html>')],
]) {
  test(`a model that ${what} loads as null, says so once and may be asked again`, async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const fetched = t.mock.method(globalThis, 'fetch', async () => answer());
    const url = `car/${what}.glb`;

    assert.equal(await loadCarModel(url, 'light', size), null);
    assert.equal(errors.mock.callCount(), 1);
    assert.match(errors.mock.calls[0].arguments[0], /car model did not load/);
    assert.equal(await loadCarModel(url, 'light', size), null);
    assert.equal(fetched.mock.callCount(), 2);
  });
}

test('a model that loads is fetched once and fitted for each caller', async (t) => {
  const bytes = read('web/public/car/light.glb');
  const fetched = t.mock.method(globalThis, 'fetch', async () => new globalThis.Response(bytes));

  const [first, second] = await Promise.all([
    loadCarModel('car/once.glb', 'light', size),
    loadCarModel('car/once.glb', 'light', size),
  ]);

  assert.equal(fetched.mock.callCount(), 1);
  assert.notEqual(first.body, second.body);
});

test('the committed car files are what the original builds', async () => {
  for (const detail of DETAILS) {
    const built = await buildCarModel(detail);
    assert.ok(
      built.equals(read(`web/public/car/${detail}.glb`)),
      `run \`node scripts/build-car-model.mjs\`: ${detail}.glb is out of date`,
    );
  }
});

test('the light car has under half the triangles of the full one', async () => {
  const triangles = async (detail) => {
    const { body, wheels } = await fitted(detail);
    return [body, ...wheels].reduce((sum, part) => sum + surfaceTriangles(part).length, 0);
  };

  assert.ok((await triangles('light')) < (await triangles('full')) / 2);
});

test('the original and its licence are unchanged', () => {
  // The licence file records the SHA-256 of the model it came with.
  const recorded = read('assets/car/model/LICENSE.txt')
    .toString('utf8')
    .match(/SHA-256: ([0-9a-f]{64})/)[1];

  assert.equal(sha256('assets/car/model/car.glb'), recorded);
  assert.equal(
    sha256('assets/car/model/LICENSE.txt'),
    '4c8cd7b71a5cececd3eb54a660a0369b8477af634e375c5946961f9df95145bd',
  );
});

test('the author and licence are credited where the model shows and in the notices', () => {
  const credited = [
    'README.md',
    'THIRD_PARTY_NOTICES.md',
    'web/index.html',
    'web/viewer.html',
    'web/crowd.html',
    'web/runs.html',
  ];
  for (const path of credited) {
    const text = read(path).toString('utf8');
    assert.match(text, /drcollect/, path);
    assert.match(text, /80s Wedge/, path);
    assert.match(text, /creativecommons\.org\/licenses\/by\/4\.0\//, path);
    assert.match(text, /simplified/, path);
  }
});

test('the simple shape gives up its geometry and keeps the shared materials', () => {
  const simple = simpleCar(size, 'light');
  const meshes = [simple.body, ...simple.wheels].flatMap((part) =>
    part.children.filter((child) => child instanceof Mesh),
  );
  let freed = 0;
  let materialsFreed = 0;
  for (const { geometry, material } of meshes) {
    geometry.addEventListener('dispose', () => (freed += 1));
    material.addEventListener('dispose', () => (materialsFreed += 1));
  }

  disposeSimpleCar(simple);

  assert.equal(meshes.length, size.boxes.length + size.wheels.length);
  assert.equal(freed, meshes.length);
  assert.equal(materialsFreed, 0);
});

/** The share of sight lines along `towards` whose nearest surface of `car` is a back face,
 * which is a face the pages do not draw. */
function backFaceShare(car, towards) {
  const bounds = new Box3().setFromObject(car);
  const centre = bounds.getCenter(new Vector3());
  const across = new Vector3(0, 1, 0).cross(towards);
  if (across.lengthSq() === 0) across.set(1, 0, 0);
  across.normalize();
  const up = new Vector3().crossVectors(towards, across);
  const ray = new Raycaster();
  let seen = 0;
  let backs = 0;
  for (let u = -2.4; u <= 2.4; u += 0.08) {
    for (let v = -2.4; v <= 2.4; v += 0.08) {
      const from = centre.clone().addScaledVector(towards, -10);
      ray.set(from.addScaledVector(across, u).addScaledVector(up, v), towards);
      const [hit] = ray.intersectObject(car);
      if (!hit) continue;
      seen += 1;
      const normal = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
      if (normal.dot(towards) > 0) backs += 1;
    }
  }
  assert.ok(seen > 100, `only ${seen} sight lines met the car`);
  return backs / seen;
}

test('no part of the car is inside out, as the pages draw front faces only', async () => {
  const bothSides = new MeshBasicMaterial({ side: DoubleSide });
  for (const detail of DETAILS) {
    const { body, wheels } = await fitted(detail);
    const car = new Group().add(body);
    wheels.forEach((wheel, index) => {
      wheel.position.set(size.wheels[index].xM, -0.35, size.wheels[index].zM);
      car.add(wheel);
    });
    car.traverse((object) => {
      if (object instanceof Mesh) object.material = bothSides;
    });
    car.updateMatrixWorld(true);

    for (const towards of [
      [0, 0, 1],
      [0, 0, -1],
      [0, -1, 0],
      [1, 0, 0],
      [-1, 0, 0],
    ]) {
      const share = backFaceShare(car, new Vector3(...towards));
      assert.ok(share < 0.01, `${detail} seen along ${towards}: ${share} of it is back faces`);
    }
  }
});

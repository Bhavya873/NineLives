// Loads the bench scene into MuJoCo, makes cars and times mj_step. The bench page's worker
// and its main thread both use it, and so does the Node test. No physics rules live here:
// the scene (car-scene.xml) holds every number.
import type { MainModule, MjData, MjModel } from '@mujoco/mujoco';

/** One car. MuJoCo simulators write to their model at every step, so none is shared. */
export interface Car {
  model: MjModel;
  data: MjData;
  tyreGeoms: ReadonlySet<number>;
  chassisBody: number;
  wheelBodies: readonly number[];
}

/** Steps per second with `cars` cars, stepped in turn. */
export interface Speed {
  cars: number;
  total_steps_per_s: number;
  steps_per_s_per_car: number;
}

/** How long to warm up and then time, in ms. */
export interface TimedRun {
  warmUpMs: number;
  runMs: number;
}

const WHEEL_NAMES = ['fl', 'fr', 'rl', 'rr'];
/** Steps each car takes between two looks at the clock. */
const CHUNK_STEPS = 12;
/** Cars go back to the start this often (10 simulated seconds), so they keep rolling. */
const RESTART_STEPS = 1200;
/** A pose is position x, y, z, then quaternion x, y, z, w, in three.js axes (+Y up). */
export const FLOATS_PER_POSE = 7;

function idOf(mujoco: MainModule, model: MjModel, type: number, name: string): number {
  const id = mujoco.mj_name2id(model, type, name);
  if (id < 0) {
    throw new Error(`The bench scene has nothing named "${name}"; regenerate car-scene.xml`);
  }
  return id;
}

function makeCar(mujoco: MainModule, sceneXml: string): Car {
  const model = mujoco.MjModel.from_xml_string(sceneXml);
  if (!model) {
    throw new Error('MuJoCo could not read the bench scene');
  }
  const geom = mujoco.mjtObj.mjOBJ_GEOM.value;
  const body = mujoco.mjtObj.mjOBJ_BODY.value;
  const car = {
    model,
    data: new mujoco.MjData(model),
    tyreGeoms: new Set(WHEEL_NAMES.map((name) => idOf(mujoco, model, geom, `tyre_${name}`))),
    chassisBody: idOf(mujoco, model, body, 'chassis'),
    wheelBodies: WHEEL_NAMES.map((name) => idOf(mujoco, model, body, `wheel_${name}`)),
  };
  resetCar(mujoco, car);
  return car;
}

/** Adds cars until there are `count`. */
export function growFleet(mujoco: MainModule, sceneXml: string, cars: Car[], count: number): void {
  while (cars.length < count) {
    cars.push(makeCar(mujoco, sceneXml));
  }
}

export function freeCars(cars: Car[]): void {
  for (const car of cars.splice(0)) {
    car.data.delete();
    car.model.delete();
  }
}

/** Puts a car back on the scene's start keyframe: on its wheels, rolling forward. */
export function resetCar(mujoco: MainModule, car: Car): void {
  mujoco.mj_resetDataKeyframe(car.model, car.data, 0);
}

/** Steps every car `steps` times, one step each in turn. */
export function stepCars(mujoco: MainModule, cars: readonly Car[], steps: number): void {
  for (let step = 0; step < steps; step += 1) {
    for (const car of cars) {
      mujoco.mj_step(car.model, car.data);
    }
  }
}

/** How many of the car's four tyres touched something in its last step. */
export function tyresDown(car: Car): number {
  const touching = new Set<number>();
  const contacts = car.data.contact;
  for (let index = 0; index < contacts.size(); index += 1) {
    const contact = contacts.get(index);
    if (!contact) {
      continue;
    }
    for (const geom of [contact.geom1, contact.geom2]) {
      if (car.tyreGeoms.has(geom)) {
        touching.add(geom);
      }
    }
    contact.delete();
  }
  contacts.delete();
  return touching.size;
}

/** Throws if a car's state broke or it left the ground: its steps would not count. */
export function checkCars(cars: readonly Car[]): void {
  cars.forEach((car, index) => {
    const finite = [car.data.qpos, car.data.qvel].every((values: Float64Array) =>
      values.every((value) => Number.isFinite(value)),
    );
    if (!finite) {
      throw new Error(`Car ${index + 1}'s state is no longer finite`);
    }
    if (tyresDown(car) === 0) {
      throw new Error(`Car ${index + 1} has no wheel on the ground`);
    }
  });
}

/** Restarts the cars and steps them for at least `durationMs`. */
function stepFor(
  mujoco: MainModule,
  cars: readonly Car[],
  durationMs: number,
): { stepsPerCar: number; elapsedMs: number } {
  cars.forEach((car) => resetCar(mujoco, car));
  let stepsPerCar = 0;
  let elapsedMs: number;
  const startMs = performance.now();
  do {
    if (stepsPerCar > 0 && stepsPerCar % RESTART_STEPS === 0) {
      checkCars(cars);
      cars.forEach((car) => resetCar(mujoco, car));
    }
    stepCars(mujoco, cars, CHUNK_STEPS);
    stepsPerCar += CHUNK_STEPS;
    elapsedMs = performance.now() - startMs;
  } while (elapsedMs < durationMs);
  checkCars(cars);
  return { stepsPerCar, elapsedMs };
}

export function timeSpeed(mujoco: MainModule, cars: readonly Car[], run: TimedRun): Speed {
  stepFor(mujoco, cars, run.warmUpMs);
  const { stepsPerCar, elapsedMs } = stepFor(mujoco, cars, run.runMs);
  const perCar = (stepsPerCar * 1000) / elapsedMs;
  return {
    cars: cars.length,
    total_steps_per_s: Math.round(perCar * cars.length),
    steps_per_s_per_car: Math.round(perCar),
  };
}

/** MuJoCo has +Z up and +Y left; the game's drawing has +Y up and +Z right. */
function writePose(car: Car, body: number, out: Float32Array, index: number): void {
  const position: Float64Array = car.data.xpos;
  const rotation: Float64Array = car.data.xquat;
  const [x = 0, y = 0, z = 0] = position.subarray(3 * body, 3 * body + 3);
  const [w = 1, qx = 0, qy = 0, qz = 0] = rotation.subarray(4 * body, 4 * body + 4);
  out.set([x, z, -y, qx, qz, -qy, w], index * FLOATS_PER_POSE);
}

/** The chassis pose and the four wheel poses (FL FR RL RR), ready for `placeCar`. */
export function carPoses(car: Car): { chassis: Float32Array; wheels: Float32Array } {
  const chassis = new Float32Array(FLOATS_PER_POSE);
  const wheels = new Float32Array(car.wheelBodies.length * FLOATS_PER_POSE);
  writePose(car, car.chassisBody, chassis, 0);
  car.wheelBodies.forEach((body, index) => writePose(car, body, wheels, index));
  return { chassis, wheels };
}

// The Runs page (web/runs.html) on its committed data set: totals equal the results files,
// one clock step for every view, and the car, plumes and force arrows equal the recording.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import * as T from 'three';

import {
  buildCar,
  contactArrows,
  CONTACT_M_PER_N,
  NOZZLES,
  PLUME_M_PER_N,
} from '../src/runs/car.ts';
import { Clock, STEPS_PER_S } from '../src/runs/clock.ts';
import {
  byStart,
  COLUMNS,
  filterPairs,
  pairRows,
  resultText,
  sortPairs,
  startText,
  totals,
} from '../src/runs/compare.ts';
import { FORMAT, parseIndex, parseReport, parseRun } from '../src/runs/data.ts';
import { momentAt, moments } from '../src/runs/events.ts';
import { niceMax, stepAt } from '../src/runs/plots.ts';
import { tiltDeg, valuesAt, wheelAngles } from '../src/runs/series.ts';
import { readUrdf } from '../src/shared/urdf.ts';
import { fitCarModel, readCarSize } from '../src/render/car-model.ts';
import { carScene } from './load-car.mjs';
import { parseXml } from './parse-xml.mjs';

const read = (path) => readFileSync(new URL(`../${path}`, import.meta.url), 'utf8');
const json = (path) => JSON.parse(read(path));

const index = parseIndex(json('public/runs/index.json'));
const [pd, hybrid] = index.evals.map((entry) =>
  parseReport(json(`public/runs/evals/${entry.id}.json`)),
);
const recording = (id, seed) => parseRun(json(`public/runs/runs/${id}/seed_${seed}.json`));

test('the totals and pass rates are those of the results files', () => {
  const published = ['pd', 'hybrid'].map(
    (name) => json(`../results/mujoco/eval_${name}_A_realistic.json`).episodes,
  );
  const [base, other] = published.map((rows) => new Map(rows.map((row) => [row.seed, row])));
  const seeds = [...base.keys()];
  const count = (test) => seeds.filter(test).length;
  const pairs = pairRows(pd, hybrid);

  assert.deepEqual(totals(pairs), {
    n: seeds.length,
    baseLanded: count((s) => base.get(s).success),
    otherLanded: count((s) => other.get(s).success),
    fixed: count((s) => !base.get(s).success && other.get(s).success),
    broken: count((s) => base.get(s).success && !other.get(s).success),
  });
  const starts = byStart(pairs);
  assert.equal(
    starts.reduce((sum, start) => sum + start.n, 0),
    seeds.length,
  );
  for (const { start, n, baseLanded, otherLanded } of starts) {
    const preset = start === 'Plain drop' ? null : start.toLowerCase().replaceAll(' ', '_');
    const of = seeds.filter((s) => other.get(s).preset === preset);
    assert.equal(n, of.length, start);
    assert.equal(baseLanded, of.filter((s) => base.get(s).success).length, start);
    assert.equal(otherLanded, of.filter((s) => other.get(s).success).length, start);
  }
});

test('the default list holds the changed runs, each with both recordings', () => {
  const changed = filterPairs(pairRows(pd, hybrid), {
    show: 'changed',
    start: '',
    result: '',
    seed: '',
  });
  assert.ok(changed.length > 0);
  for (const { seed } of changed) {
    assert.ok(index.recorded_seeds.includes(seed), `seed ${seed} is not recorded`);
    for (const entry of index.evals) assert.equal(recording(entry.id, seed).seed, seed);
  }
});

const row = (seed, extra = {}) => ({
  seed,
  success: true,
  crash_cause: null,
  preset: null,
  strength: null,
  duration_s: 1,
  touchdown_fall_m_s: null,
  ...extra,
});

test('a report without a status or a start type says only what it holds', () => {
  assert.equal(resultText(row(0, { success: false })), 'Did not land, no crash');
  assert.equal(resultText(row(0, { success: false, crash_cause: 'hard_impact' })), 'Hard impact');
  assert.equal(startText(row(0)), 'Plain drop');
  assert.equal(startText(row(0, { preset: 'scripted_flip' })), 'Scripted flip');
});

test('filters pick by change, start, result and seed', () => {
  const pairs = pairRows(
    [row(1), row(2), row(3, { success: false }), row(14, { preset: 'scripted_flip' })],
    [row(1), row(2, { success: false, crash_cause: 'stuck' }), row(3), row(14)],
  );
  const seeds = (filter) =>
    filterPairs(pairs, { show: 'all', start: '', result: '', seed: '', ...filter }).map(
      (pair) => pair.seed,
    );
  assert.deepEqual(seeds({ show: 'changed' }), [2, 3]);
  assert.deepEqual(seeds({ show: 'broken' }), [2]);
  assert.deepEqual(seeds({ show: 'fixed' }), [3]);
  assert.deepEqual(seeds({ show: 'failing' }), [2]);
  assert.deepEqual(seeds({ result: 'Stuck' }), [2]);
  assert.deepEqual(seeds({ seed: ' 1 ' }), [1, 14]);
  assert.deepEqual(seeds({ start: 'Plain drop' }), [1, 2, 3, 14]);
});

test('sorting puts missing values last in both directions', () => {
  const rows = [row(1), row(2, { strength: 2 }), row(3, { strength: 1 })];
  const pairs = pairRows(rows, rows);
  const strength = COLUMNS.find((column) => column.name === 'strength');
  const seeds = (direction) => sortPairs(pairs, strength, direction).map((pair) => pair.seed);
  assert.deepEqual(seeds(1), [3, 2, 1]);
  assert.deepEqual(seeds(-1), [2, 3, 1]);
});

test('evals of different seeds are not paired', () => {
  assert.throws(() => pairRows([row(1)], [row(2)]), /same seeds/);
  assert.throws(() => pairRows([row(1)], [row(1), row(2)]), /same seeds/);
});

test('one clock step serves seeking, stepping, playing and slow motion', () => {
  let changes = 0;
  const clock = new Clock(() => {
    changes += 1;
  });
  clock.load(240, 60);
  assert.deepEqual([clock.step, clock.seconds, clock.playing], [60, 0.5, false]);
  clock.nudge(1);
  clock.nudge(-2);
  assert.equal(clock.step, 59);
  clock.seek(999);
  assert.equal(clock.step, 240);

  clock.play();
  assert.equal(clock.step, 1, 'playing from the end starts again');
  clock.advance(0.5);
  assert.equal(clock.step, 1 + STEPS_PER_S / 2);
  clock.rate = 0.25;
  // Frames shorter than a step add up instead of being lost.
  for (let frame = 0; frame < 60; frame += 1) clock.advance(1 / 60);
  assert.ok(Math.abs(clock.step - (1 + STEPS_PER_S * 0.75)) <= 1, String(clock.step));
  clock.advance(100);
  assert.deepEqual([clock.step, clock.playing], [240, false]);
  assert.ok(changes > 5);
});

test('a position on the plots is the step drawn there', () => {
  const [left, right, width, end] = [92, 12, 704, 600];
  assert.equal(stepAt(left, end, width), 0);
  assert.equal(stepAt(width - right, end, width), end);
  assert.equal(stepAt(left + (width - left - right) / 2, end, width), end / 2);
  assert.deepEqual([niceMax(0), niceMax(3), niceMax(180)], [1, 5, 200]);
});

test('events come from the recording and end where it does', () => {
  const seed = index.recorded_seeds[0];
  const run = recording('hybrid-pd-ai', seed);
  const found = moments(run, recording('pd', seed));
  const steps = found.map((moment) => moment.step);
  assert.deepEqual(
    steps,
    [...steps].sort((a, b) => a - b),
  );
  assert.deepEqual(found.at(-1), { name: 'End', step: run.steps });
  assert.equal(
    found.find((moment) => moment.name === 'AI takes over')?.step,
    run.ai_in_control.indexOf(1) + 1 || undefined,
  );
  assert.equal(momentAt(found, 0), -1);
  assert.equal(momentAt(found, run.steps), found.length - 1);
  assert.ok(!moments(run, run).some((moment) => moment.name === 'Runs part'));
});

test('the last step has no start-of-step values', () => {
  const run = recording('pd', index.recorded_seeds[0]);
  assert.equal(valuesAt(run, 'suspension_m', run.steps), null);
  assert.equal(valuesAt(run, 'accelerometer_m_s2', run.steps), null);
  assert.equal(valuesAt(run, 'position_m', run.steps).length, 3);
  assert.equal(valuesAt(run, 'position_m', run.steps + 1), null);
  assert.ok(tiltDeg({ rotation_xyzw: [1, 0, 0, 0] }, 1) > 179.9);
});

test('a file the page cannot read is refused with its reason', () => {
  const run = json(`public/runs/runs/pd/seed_${index.recorded_seeds[0]}.json`);
  assert.throws(() => parseRun({ ...run, format: 'v0' }), new RegExp(`reads ${FORMAT}`));
  assert.throws(() => parseRun({ ...run, thrust_n: run.thrust_n.slice(1) }), /thrust_n/);
  assert.throws(() => parseRun({ ...run, contacts: [] }), /contacts/);
  assert.throws(() => parseReport({}), /episodes/);
  const data = json('public/runs/index.json');
  assert.throws(() => parseIndex({ ...data, evals: data.evals.slice(1) }), /fewer than two/);
  const third = { id: 'new', label: 'New', controller: 'hybrid' };
  assert.equal(parseIndex({ ...data, evals: [...data.evals, third] }).evals.length, 3);
});
test('a course hull is read, and one without corners is refused', () => {
  const run = json(
    `public/runs/runs/pd/seed_${parseIndex(json('public/runs/index.json')).recorded_seeds[0]}.json`,
  );
  const hull = {
    name: 'course 0',
    shape: 'hull',
    position_m: [0, 0, 0],
    orientation_xyzw: [0, 0, 0, 1],
    half_size_m: [0, 0, 0],
    points_m: [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1],
  };
  const withHull = (changes) => parseRun({ ...run, obstacles: [{ ...hull, ...changes }] });

  assert.deepEqual(withHull({}).obstacles[0].points_m, hull.points_m);
  assert.throws(() => withHull({ points_m: undefined }), /corners/);
  assert.throws(() => withHull({ points_m: hull.points_m.slice(3) }), /four or more/);
  assert.throws(() => withHull({ shape: 'sphere' }), /unknown shape sphere/);
});

const material = new T.MeshBasicMaterial();
const urdf = readUrdf(parseXml(read(`public/runs/${index.car}`)));

/** A committed run and a step of it where the car fires, touches the ground and steers or
 * compresses its springs. */
function busyMoment() {
  for (const seed of index.recorded_seeds) {
    const run = recording('hybrid-pd-ai', seed);
    for (let step = 1; step < run.steps; step += 1) {
      const thrusting = valuesAt(run, 'thrust_n', step).some((n) => n > 0);
      const sprung = valuesAt(run, 'suspension_m', step).some((m) => m > 0.01);
      if (thrusting && sprung && run.contacts[step - 1].length > 0) return { run, step };
    }
  }
  throw new Error('No committed run has thrust, contact and compression at once');
}

const near = (actual, expected, what) => {
  assert.ok(
    actual.distanceTo(expected) < 1e-5,
    `${what}: ${actual.toArray()} is not ${expected.toArray()}`,
  );
};

test("the car's wheels and plumes are where the recording puts them", () => {
  const { run, step } = busyMoment();
  const car = buildCar(urdf, { skin: material, edge: material, plume: material });
  const angles = wheelAngles(run)[step - 1];
  car.pose(run, step, angles);
  car.group.updateMatrixWorld(true);

  const position = new T.Vector3().fromArray(valuesAt(run, 'position_m', step));
  const turn = new T.Quaternion().fromArray(valuesAt(run, 'rotation_xyzw', step)).normalize();
  const world = (x, y, z) => new T.Vector3(x, y, z).applyQuaternion(turn).add(position);
  const direction = (x, y, z) => new T.Vector3(x, y, z).applyQuaternion(turn);

  const suspension = valuesAt(run, 'suspension_m', step);
  const steering = valuesAt(run, 'steering_rad', step)[0];
  // Hubs of FL, FR, RL, RR: forward, up, right from the car's centre.
  const hubs = [
    [1.3, -0.3, -0.85],
    [1.3, -0.3, 0.85],
    [-1.3, -0.3, -0.85],
    [-1.3, -0.3, 0.85],
  ];
  for (const [i, name] of ['fl', 'fr', 'rl', 'rr'].entries()) {
    const wheel = car.group.getObjectByName(`wheel_${name}`);
    const [x, y, z] = hubs[i];
    near(wheel.getWorldPosition(new T.Vector3()), world(x, y + suspension[i], z), name);
    const steer = i < 2 ? steering : 0;
    // The axle is the URDF's +Y (left), turned by the steering.
    const axle = new T.Vector3(0, 1, 0).applyQuaternion(wheel.getWorldQuaternion(turn.clone()));
    near(axle, direction(-Math.sin(steer), 0, -Math.cos(steer)), `${name} axle`);
  }
  // A rear wheel's forward spoke turns down as it rolls forward.
  const spoke = new T.Vector3(1, 0, 0).applyQuaternion(
    car.group.getObjectByName('wheel_rl').getWorldQuaternion(new T.Quaternion()),
  );
  near(spoke, direction(Math.cos(angles[2]), -Math.sin(angles[2]), 0), 'spin');

  const thrust = valuesAt(run, 'thrust_n', step);
  const push = { L: [0, 1, 0], S_FL: [0, 0, 1], S_RL: [0, 0, 1], B: [1, 0, 0] };
  for (const [i, name] of NOZZLES.entries()) {
    const plume = car.plumes[i];
    assert.equal(plume.visible, thrust[i] > 0, name);
    if (!plume.visible) continue;
    const axis = push[name] ?? push[name[0]] ?? [0, 0, -1];
    const tip = plume.localToWorld(new T.Vector3());
    const end = plume.localToWorld(new T.Vector3(-1, 0, 0));
    near(
      end.sub(tip),
      direction(...axis).multiplyScalar(-thrust[i] * PLUME_M_PER_N),
      `${name} plume`,
    );
  }
  car.pose(run, run.steps + 1, angles);
  assert.ok(
    car.plumes.every((plume) => !plume.visible),
    'an ended run fires nothing',
  );
});

test('the car model is off until switched on, then stands in for the shapes', async () => {
  const size = readCarSize(urdf);
  const model = fitCarModel(await carScene('light'), size, 'light');
  const car = buildCar(urdf, { skin: material, edge: material, plume: material });
  const shape = car.group.getObjectByName('chassis').children[0];

  const show = car.addModel(model);
  assert.deepEqual([model.body.visible, shape.visible], [false, true]);
  show(true);
  assert.deepEqual([model.body.visible, shape.visible], [true, false]);

  // On the car, each wheel turns with its link, and its hub cap still faces out.
  car.group.updateMatrixWorld(true);
  model.wheels.forEach((wheel, i) => {
    const hub = wheel.getWorldPosition(new T.Vector3());
    assert.ok(Math.abs(hub.x - size.wheels[i].xM) < 0.01, `wheel ${i} fore and aft`);
    assert.ok(Math.abs(hub.z - size.wheels[i].zM) < 0.01, `wheel ${i} across`);
    const cap = new T.Box3().setFromObject(wheel.getObjectByName('rim')).getCenter(new T.Vector3());
    assert.equal(Math.sign(cap.z), Math.sign(size.wheels[i].zM), `wheel ${i} faces in`);
  });
  show(false);
  assert.deepEqual([model.body.visible, shape.visible], [false, true]);
});

test('each force arrow starts at its contact and follows its force', () => {
  const { run, step } = busyMoment();
  const values = run.contacts[step - 1];
  const arrows = contactArrows(run, step, 0xff0000).children;
  assert.equal(arrows.length, values.length / 6);
  for (const [i, arrow] of arrows.entries()) {
    const at = new T.Vector3().fromArray(values, i * 6);
    const force = new T.Vector3().fromArray(values, i * 6 + 3);
    near(arrow.position, at, 'position');
    near(
      new T.Vector3(0, 1, 0).applyQuaternion(arrow.quaternion),
      force.clone().normalize(),
      'direction',
    );
    assert.ok(Math.abs(arrow.cone.position.y - force.length() * CONTACT_M_PER_N) < 1e-9);
  }
  assert.equal(contactArrows(run, run.steps, 0).children.length, 0);
});

test('a joint is read with how far it moves, and none without a limit', () => {
  const read = (limit) =>
    readUrdf(
      parseXml(
        `<robot><joint name="j" type="revolute"><parent link="a"/><child link="b"/>${limit}</joint></robot>`,
      ),
    ).joints[0].limit;

  assert.deepEqual(read('<limit lower="-0.5" upper="0.4"/>'), { lower: -0.5, upper: 0.4 });
  assert.deepEqual(read('<limit upper="0.2"/>'), { lower: 0, upper: 0.2 });
  assert.equal(read(''), null);
  assert.throws(() => read('<limit upper="far"/>'), /"far"/);
});

test('a URDF the page cannot draw is refused', () => {
  assert.throws(() => readUrdf(parseXml('<mesh/>')), /<robot>/);
  assert.throws(
    () => readUrdf(parseXml('<robot><link name="a"><collision/></link></robot>')),
    /<geometry>/,
  );
  assert.throws(() => buildCar(readUrdf(parseXml('<robot></robot>')), {}), /chassis/);
});

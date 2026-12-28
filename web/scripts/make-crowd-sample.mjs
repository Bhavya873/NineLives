// Writes public/crowd/sample.json, the recorded drops the 256-car crowd view (crowd.html)
// replays. Every pose comes from the sim: the wasm Crowd flies Stage A drops with the
// shipped policy. Run `npm run wasm:release` first, then `node scripts/make-crowd-sample.mjs`.
import { createHash } from 'node:crypto';
import { writeFileSync } from 'node:fs';

import { Quaternion, Vector3 } from 'three';

import { Crowd, CrowdOutcome, policyJson } from '../tests-node/load-wasm.mjs';

const DROPS = 16;
const FIRST_SEED = 0;
const MODE = 'realistic';
const TICK_RATE_HZ = 120;
const TICKS_PER_FRAME = 8;
const POSE = 7;
const WHEELS = 4;

const round = (value) => Math.round(value * 1000) / 1000;

/** The wheels' poses in car 0's body frame at the first tick, for drawing them. */
function wheelMounts(chassis, wheels) {
  const bodyAt = new Vector3().fromArray(chassis, 0);
  const inverse = new Quaternion().fromArray(chassis, 3).invert();
  return Array.from({ length: WHEELS }, (_, wheel) => {
    const at = new Vector3().fromArray(wheels, wheel * POSE);
    at.sub(bodyAt).applyQuaternion(inverse);
    const turn = inverse.clone().multiply(new Quaternion().fromArray(wheels, wheel * POSE + 3));
    return [...at.toArray(), ...turn.toArray()].map(round);
  });
}

const crowd = new Crowd(policyJson, MODE, BigInt(FIRST_SEED), DROPS);
const start = crowd.chassis_poses();
const mounts = wheelMounts(start, crowd.wheel_poses());
const tracks = Array.from({ length: DROPS }, () => []);
const ended = new Array(DROPS).fill(false);

/** Appends the current pose of every car whose drop had not ended at the last frame.
 * x and z are stored from the car's start point, so each car stays over its own cell. */
function record() {
  const chassis = crowd.chassis_poses();
  const outcomes = crowd.outcomes();
  tracks.forEach((track, car) => {
    if (ended[car]) {
      return;
    }
    const pose = Array.from(chassis.subarray(car * POSE, (car + 1) * POSE));
    pose[0] -= start[car * POSE];
    pose[2] -= start[car * POSE + 2];
    track.push(...pose.map(round));
    ended[car] = outcomes[car] !== CrowdOutcome.Running;
  });
}

record();
let ticks = 0;
let running = true;
while (running) {
  running = crowd.step();
  ticks += 1;
  if (ticks % TICKS_PER_FRAME === 0 || !running) {
    record();
  }
}

const names = { [CrowdOutcome.Landed]: 'landed', [CrowdOutcome.Crashed]: 'crashed' };
const outcomes = Array.from(crowd.outcomes(), (code) => names[code] ?? 'timed_out');
const sample = {
  generated_by: 'web/scripts/make-crowd-sample.mjs',
  stage: 'A',
  mode: MODE,
  policy_sha256: createHash('sha256').update(policyJson).digest('hex'),
  first_seed: FIRST_SEED,
  frames_per_second: TICK_RATE_HZ / TICKS_PER_FRAME,
  pose_layout: ['x', 'y', 'z', 'qx', 'qy', 'qz', 'qw'],
  wheel_mounts: mounts,
  drops: tracks.map((poses, car) => ({
    seed: FIRST_SEED + car,
    outcome: outcomes[car],
    poses,
  })),
};
const file = new URL('../public/crowd/sample.json', import.meta.url);
writeFileSync(file, `${JSON.stringify(sample)}\n`);

const reach = Math.max(
  ...tracks.flatMap((t) => t.filter((_, i) => i % POSE === 0 || i % POSE === 2).map(Math.abs)),
);
const top = Math.max(...tracks.flatMap((t) => t.filter((_, i) => i % POSE === 1)));
console.log(`outcomes: ${outcomes.join(' ')}`);
console.log(`max horizontal drift ${reach} m, max height ${top} m`);

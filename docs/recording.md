# Recorded runs

`python -m ninelives.eval --simulator mujoco --record ...` writes each chosen run of an eval
to its own [MCAP](https://mcap.dev) file of protobuf messages in zstd chunks, which the
official MCAP libraries and other robotics tools can open. The recorder is C++
(`cpp/src/recorder.cpp`). Only MuJoCo evals are recorded: not training, Rapier or the game.

## Commands

```bash
# build cpp/ first (CONTRIBUTING.md); it needs protobuf and zstd from the system
python -m ninelives.eval --controller pd --stage A --simulator mujoco --record all
python -m ninelives.eval ... --record failed            # runs that did not succeed
python -m ninelives.eval ... --record 3,17,40           # these seeds
python -m ninelives.eval ... --record changed --baseline results/mujoco/eval_pd_A_realistic.json
python -m ninelives.replay_recording runs/recordings/pd_A_realistic/seed_3.mcap
python -m ninelives.measure_recording                   # results/recording_speed.json
```

Files go to `--record-dir`, by default `runs/recordings/<controller>_<stage>_<mode>/`
(git-ignored), one `seed_<n>.mcap` per run. A folder that already holds recordings is
refused, so nothing is overwritten. `changed` keeps the runs whose `success` or
`crash_cause` differs from the baseline report's, which must be of the same controller,
stage, mode, `widened` setting and seeds. The eval's report is the same with or without recording.

## Topics

One message per physics step (1/120 s) on each topic, except `/car/events` and
`/world/obstacles`. A message's `sequence` is its step, counted from 1, and its log and
publish times are the step's end in simulated time. No file holds a clock time.

| Topic | Schema | What |
|---|---|---|
| `/tf` | `foxglove.FrameTransform` | The car's pose, frame `car` in `world` |
| `/car/velocity` | `Velocity` | Linear (m/s) and angular (rad/s) velocity, world frame |
| `/car/thrusters` | `Thrusters` | Per nozzle: the controller's command, the valve command, the valve opening, the thrust (N) |
| `/car/tank` | `Tank` | Air left and used (kg), seconds idle, thrust gate |
| `/car/wheels` | `Wheels` | Per wheel: contact, spring compression (m) and speed (m/s), spin (rad/s); steering angle (rad) |
| `/car/contacts` | `Contacts` | Each point of the car on the ground: part, position (m), force on the car (N), distance (m) |
| `/car/sensors` | `Sensors` | Accelerometer (m/s², body frame), gyro (rad/s), orientation |
| `/car/controller` | `Controller` | Hybrid's AI/PD choice and envelope flag; PD's asked and predicted wrench |
| `/car/events` | `Event` | The rules' events (take-off, save, hard landing, crash, ...) as JSON |
| `/world/obstacles` | `Obstacles` | Once, at time 0: the fixed obstacles (on stages A and B, the ground plane) |

Vectors use the repo's axes (SPEC §4): world +Y up; car body +X forward, +Y up, +Z right.
Nozzles are `L_FL L_FR L_RL L_RR S_FL S_RL S_FR S_RR B_L B_R`, wheels `FL FR RL RR`.

The pose, velocities, valves, tank and wheel spin are those at the **end** of the step, and
the steering angle is the one the step was driven with. The contacts, forces, sensors and
spring compression and speed describe its **start**: MuJoCo evaluates them there, then
moves the car.

There is no sensor noise: the sensors are MuJoCo's own readings of the simulated car.

## Metadata

The metadata record `run` holds `schema_version`, `seed`, `controller`, `stage`, `mode`,
`widened`, `result` (the run's report row as JSON), `policy_hash` ("none" without a
policy), `controller_config_hash`, `generator_config_hash` (scenarios.toml, which draws the
start), `physics_hash`, `car_model_hash` (`physics_hash` does not cover the MuJoCo car),
`mujoco_version` and `git_sha` (with `-dirty` if code or configs differ from the commit).

## Versioning

Our schemas are the package `ninelives.recording.v1` (`cpp/proto/`), and each file carries
them, so a reader needs none of this repo. A field may be added within v1. Changing what a
field means takes a new package, v2, and `replay_recording` refuses a version it does not
read. `foxglove.FrameTransform` is Foxglove's published schema, copied unchanged.

## Flying a run again

`replay_recording` flies the seed with the recorded controller and compares every message
of every step, byte for byte. It exits non-zero at the first difference, naming the step
and topic. It refuses a run if the policy, a config, the car model or MuJoCo differs, and
says which. A different git commit is only reported. Pass `--policy` if the run used a
policy other than `models/policy.json`. The same build on the same machine gives identical
files; another machine or build may not.

## Failure

A run's file is `seed_<n>.mcap.partial` until every kept file is completely written; only
then are they renamed to `.mcap`. A write that fails (a full disk, a permission) ends the
eval with the file's name and the system's reason, writes no report and deletes the partial
files. A killed process leaves only `.partial` files.

## Cost

The simulator thread copies a fixed-size record per car and step into a bounded queue; one
writer thread serialises, compresses and writes. A full queue makes the simulator wait,
and the eval logs how often.

**The goal of at most 5% slower is missed.** On an Apple M1 Pro (6 performance cores), the PD
eval of 1,000 runs on stage A took 1.17 s without recording and 2.01 s with `--record all`,
72% longer (medians of 5 runs each in fresh processes, taking turns;
`results/recording_speed.json`). A run's file is 215 kB on average, about 857 bytes a step,
and peak memory rose from 0.66 GB to about 1.3 GB, mostly the 1,000 open writers' buffers.

The unrecorded eval is fast enough that several costs each exceed 5% of it on their own:
creating 1,000 files, completing them at the end, and handing the controllers' state from
Rust to C++ each step. Compressing and writing run beside the simulator but share its cores.
Writing with four threads instead of one gained about 5% of the recorded eval's time, too
little to keep. A longer eval pays the same per step; recording fewer runs (`--record` with
seeds) costs less. `--record failed` and `changed` record every run and delete the rest,
because how a run ends is known only at its end, so they cost what `all` does.

# Recorded runs

`python -m ninelives.eval --simulator mujoco --record ...` writes each chosen run of an eval
to its own [MCAP](https://mcap.dev) file of protobuf messages in zstd chunks, which the
official MCAP libraries and other robotics tools can open. The recorder is C++
(`cpp/src/recorder.cpp`). Every run a MuJoCo eval flies can be recorded: on the current or
the reported car (`--car`), on randomized cars (`--dr`, with or without `--keep-mode`), with
wind and shoves (`--outside-forces`), on each car's own course and on generated or saved
scenarios (`--stage G`, `--scenarios`; [training-setup.md](training-setup.md#scenarios-stage-g)).
Training, Rapier and the game are not recorded.

## Commands

```bash
# build cpp/ first (CONTRIBUTING.md); it needs protobuf and zstd from the system
python -m ninelives.eval --controller pd --stage A --simulator mujoco --record all
python -m ninelives.eval ... --stage F --dr --record all # randomized cars on their courses
python -m ninelives.eval ... --stage E --dr --record all # Chaos knocks in wind
python -m ninelives.eval ... --stage C --boost --record all # Boost held all the way
python -m ninelives.eval ... --stage F --outside-forces 0.5 --record all # wind and shoves
python -m ninelives.eval ... --stage G --record all    # generated scenarios
python -m ninelives.eval ... --record failed            # runs that did not succeed
python -m ninelives.eval ... --record 3,17,40           # these seeds
python -m ninelives.eval ... --record changed --baseline results/mujoco/eval_pd_A_realistic.json
python -m ninelives.replay_recording <root>/recordings/pd_A_realistic/seed_3.mcap
# results/recording_speed.json; --before is another checkout's build, see Cost
python -m ninelives.measure_recording --before <PYTHONPATH>
```

Files go to `--record-dir`, by default `recordings/<controller>_<stage>_<mode>/` (with
`_dr` for randomized cars, `_reported` for the reported car and `_outside<strength>` for wind
and shoves, as the report is named) under the
storage root (`configs/run_storage.toml`; unless set, `runs/` in the main checkout, which all
git worktrees share), one `seed_<n>.mcap` per run. [run-analysis.md](run-analysis.md) turns
them into Parquet tables and shows the space they take. A folder that already holds recordings is
refused, so nothing is overwritten. `changed` keeps the runs whose `success` or
`crash_cause` differs from the baseline report's, which must be of the same simulator
(MuJoCo), controller, stage, mode, car, `widened`, `randomized`, outside-force and (stage G) obstacle settings and seeds (a
report does not say whether `--keep-mode` was given). The eval's report is the same with or without recording.
A stage G seed whose scenario is impossible is not flown, so it has no file, and naming it
is refused ([training-setup.md](training-setup.md#impossible-scenarios)).

## The Runs page

`web/runs.html` shows recordings from the files in `web/public/runs/`, which this command
writes (it needs the C++ build):

```bash
python -m ninelives.build_run_triage --eval PD=pd --eval "Hybrid (PD + AI)=hybrid" \
    --out web/public/runs --replace
```

Each `--eval` is `<label>=<controller>[:<policy file>]`; give two or more, for example
`--eval New=hybrid:runs/new/policy.json`. `--stage`, `--mode`, `--seed` (first seed),
`--episodes`, `--car`, `--dr` and `--keep-mode` apply to all of them. It records every seed whose
`success` or `crash_cause` differs between any two evals, and the first `--shared-failures`
(10) others that failed in all of them. The folder is written whole or not at all, and is
replaced only with `--replace`. The committed set is the command above on seeds 0 to 999:
69 recorded seeds, 16 MB.

| File | What |
|---|---|
| `index.json` | The evals (label, controller, hashes, commit), their shared settings (`randomize_mode` false with `--keep-mode`) and the recorded seeds |
| `evals/<id>.json` | An eval's report, unchanged |
| `car-<hash>.urdf` | The car model the recordings flew, named by `car_model_hash` |
| `runs/<id>/seed_<n>.json` | One run: a flat array per quantity (format `ninelives.run_triage.v1`), stored as 32-bit floats |

In a run file index i is step i + 1 at its **end**, and every step is kept. The recording's
pose, velocities, thrust, tank, wheel spin and controller flag belong to that moment. Its
contacts, suspension, wheel contact and accelerometer describe the **start** of their step
(see Topics below), so the command takes a step's values from the next step's messages:
those arrays are one step shorter, and the page says they are not recorded at the last step.

The page draws the ground and a course's solids (boxes and hulls). It does **not** draw
what is not solid: kick plates (all of a Stage F course), flip plates, slippery patches, other
floor markings and the course's bounds. They are in the recording (`/world/course`). With `--dr` the page
draws the car of the URDF, not the mass, centre of mass or nozzle forces that run drew.

The page adds up the wheels' spin rate to draw their angle, which is not recorded. It marks
where two runs part at the first step they are more than 0.1 m or 2° of tilt apart. A
report has no status for a run that neither landed nor crashed, so the page says
"Did not land, no crash".

## Topics

One message per physics step (1/120 s) on each topic, except `/car/events`,
`/world/obstacles` and `/world/course`. A message's `sequence` is its step, counted from 1, and its log and
publish times are the step's end in simulated time. No file holds a clock time.

| Topic | Schema | What |
|---|---|---|
| `/tf` | `foxglove.FrameTransform` | The car's pose, frame `car` in `world` |
| `/car/velocity` | `Velocity` | Linear (m/s) and angular (rad/s) velocity, world frame |
| `/car/thrusters` | `Thrusters` | Per nozzle: the controller's command, the valve command, the valve opening, the thrust (N) |
| `/car/tank` | `Tank` | Air left and used (kg), seconds idle, thrust gate |
| `/car/wheels` | `Wheels` | Per wheel: contact, spring compression (m) and speed (m/s), spin (rad/s); steering angle (rad) |
| `/car/contacts` | `Contacts` | Each point of the car on the ground: part, position (m), force on the car (N), distance (m): negative on overlap and never positive while the contact pushes; for a fast part not yet at the surface it is not the gap |
| `/car/sensors` | `Sensors` | Accelerometer (m/s², body frame), gyro (rad/s), orientation |
| `/car/controller` | `Controller` | Hybrid's AI/PD choice and envelope flag; PD's asked and predicted wrench |
| `/car/events` | `Event` | The rules' events (take-off, save, hard landing, crash, ...) as JSON |
| `/world/obstacles` | `Obstacles` | Once, at time 0: what this run's car can hit: the ground plane and its course's boxes and convex hulls (a hull's corners are in its own frame, `points_m`) |
| `/world/course` | `Course` | Once, at time 0: the run's course as course-file JSON (SPEC §7.11), with start, bounds and every piece, such as Stage F's kick plate and its impulse, or a slippery patch and its grip. No message without a course (Stages A and B) |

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
`physics_fingerprint` is the report's fingerprint as JSON (hash, platform, MuJoCo version and
each flight's hash; [CONTRIBUTING.md](../CONTRIBUTING.md#checking-that-the-physics-did-not-move)),
or `no fingerprint` in a file made without one.

A stage G run also holds `scenario`, the run's whole scenario as its saved file, and
`obstacles_hash`, the fingerprint of the obstacle settings it was drawn with.

It also holds what is needed to draw the car again: `car` (`current` or `reported`),
`randomized`, `randomize_mode` (false with `--keep-mode`) and `boost` (true with `--boost`,
which holds Boost for the whole run). `outside_forces` is the run's `[outside_forces]` setting
as JSON (`strength`, `wind`, `shoves`). Each wind and shove comes from `seed`, so nothing else
is kept. A randomized run has `drawn`,
a JSON object of every value the run drew:

| Name | What |
|---|---|
| `mass_kg`, `center_of_mass_m`, `inertia_kg_m2` | Dry mass; centre of mass offset (body frame); roll, yaw and pitch inertia |
| `max_force_n` | By nozzle name; 0 for a stuck one |
| `stuck_nozzle` | null, or the stuck nozzle's name and the force it had while healthy (N) |
| `valve_time_constant_s`, `latency_control_steps` | Valve lag; control steps of delay |
| `tyre_friction_slip`, `ground_friction` | Tyre grip; friction of the ground |
| `thrust_scale`, `unlimited_air`, `tank_capacity_kg` | The mode's thrust scale and tank (the preset's with `--keep-mode`) |
| `noise_gravity_dir`, `noise_spin_rad_s`, `noise_speed_m_s`, `noise_height_m` | Standard deviations of the noise on what the controller sees |
| `wind_strength`, `wind_direction_yaw_rad` | The wind: its strength as a fraction of the Storm level, and where it blows towards. The gusts come from `seed` |

## Versioning

Our schemas are the package `ninelives.recording.v1` (`cpp/proto/`), and each file carries
them, so a reader needs none of this repo. A field may be added within v1. Changing what a
field means takes a new package, v2, and `replay_recording` refuses a version it does not
read. Files from before randomized cars and courses were recorded lack `car`, `randomized`,
`randomize_mode` and `/world/course`; they are read as the current car, not randomized. A file
without `boost` flew without it, and one without `outside_forces` flew without wind and shoves
from that setting. Its start is still refused if `scenarios.toml` has changed since, as it did
when `[outside_forces]` was added. A `result` without `body_touched` or `settle_after_landing_s` is compared without it. `foxglove.FrameTransform` is Foxglove's published schema, copied unchanged.

## Flying a run again

`replay_recording` flies the seed with the recorded controller and compares every message
of every step, byte for byte. It exits non-zero at the first difference, naming the step
and topic. It refuses a run if the policy, a config, the car model or MuJoCo differs, and
says which. For a randomized run it also names every drawn value that differs from the
file's `drawn`, with both, whether it refuses the run (an edited range in
`scenarios.toml`) or not (changed code). A stage G run is flown from its `scenario`, so
changed obstacle settings do not stop it. A different git commit is only reported. Pass `--policy` if the run used a
policy other than `models/policy.json`. The same build on the same machine gives identical
files; another machine or build may not.

## Failure

A run's file is `seed_<n>.mcap.partial` until every kept file is completely written; only
then are they renamed to `.mcap`. A write that fails (a full disk, a permission) ends the
eval with the file's name and the system's reason, writes no report and deletes the partial
files. A killed process leaves only `.partial` files. If renaming itself fails partway, the
files already renamed stay: each of them is complete.

## Cost

The simulator thread copies a fixed-size record per car and step into a bounded queue; one
writer thread serialises, compresses and writes. A full queue makes the simulator wait,
and the eval logs how often.

**The goal of at most 5% slower is missed.** PD evals of 1,000 runs (seeds 28,620,000 to
28,620,999) on an Apple M1 Pro (6 performance cores), without recording and with
`--record all`, medians of 5 runs each in fresh processes, all cases taking turns
(`results/recording_speed.json`):

| Eval | Without | With | Slower | A run's file | Bytes a step | Peak memory |
|---|---|---|---|---|---|---|
| Stage A, before random cars and courses were recorded | 1.49 s | 2.32 s | 56% | 219 kB | 857 | 0.65 to 1.29 GB |
| Stage A, now | 1.46 s | 2.26 s | 55% | 222 kB | 868 | 0.65 to 1.31 GB |
| Stage F, random cars (`--dr`), now | 4.23 s | 5.74 s | 36% | 688 kB | 796 | 0.66 to 1.32 GB |

Other programs were running (load average 4.5 to 11), so single times vary; the two Stage A
rows differ by less than that. "Before" is commit `106aa57`, built in a second checkout
and given to `--before`. A Stage F run lasts longer than a Stage A drop, so its file is
larger.

`measure_recording` times whole evals, so a new run of it also counts the physics fingerprint each eval now flies; the figures above are from before it.

Compressing and writing run beside the simulator but share its cores. Recording fewer runs
(`--record` with seeds) costs less. `--record failed` and `changed` record every run and
delete the rest, because how a run ends is known only at its end, so they cost what `all`
does.

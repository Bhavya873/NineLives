# ADR-005: How the browser game moves to MuJoCo

**Status:** Proposed
**Date:** 2026-12-31
**Deciders:** Bhavya Modi (owner)
**Follows:** [ADR-004](004-mujoco-simulator-in-cpp.md) (MuJoCo is the one simulator; Rapier is removed last)

This is a plan. Nothing in it is built yet.

## Decision

Take option **(a)**: build the C++ car (`cpp/`) with Emscripten as its own wasm module, keep the game's rules in Rust (`crates/nl-wasm`), and let TypeScript pass each physics step between the two, as Python does in training.

Rust and C++ cannot be linked into one wasm file, so the choice is between two modules and one language:

- **(a)** two wasm modules, the rules stay in Rust.
- **(b)** one wasm module, all rules rewritten in C++.

### Settled before this plan

- 60 frames a second on a computer and 30 on a phone. Physics is always 120 steps a second.
- A slower phone gets simpler graphics, then a "best on a computer" message. The move goes on either way.
- The move runs beside AI training and does not wait for it.
- No step changes training's physics: the physics fingerprint is the same before and after.
- Tracks are judged by physics and [hard hits](../research/hard-hits.md), never by matching Rapier.

## The two options compared

| | (a) C++ car, Rust rules | (b) all rules in C++ |
|---|---|---|
| Rules kept twice | The car's forces are in Rust and C++ today (ADR-004, "Cost"); Rapier's removal ends that, except the actuator model PD and stunts use. Observations, reward, events and episode rules stay one code. The row layouts are declared in both and checked. | Observations, reward, events, episode rules, controllers, policy, courses and stunts exist twice until training also moves to C++. [The C++ plan](../plans/cpp-migration.md) puts a full port at about 22,000 lines of source and 15,000 of tests and examples. |
| Download | Two modules. Rust rules without Rapier: not measured. Car with MuJoCo built from source: not measured. For scale, gzipped: today's game with Rapier 1.10 MB, npm MuJoCo with its loader 1.71 MB ([TECHNICAL 9.1](../TECHNICAL.md)), an earlier custom build with a spike car 1.27 MB ([tracks](../research/cpp-tracks.md)). | One module, not measured. It drops the Rust module, so it should be the smaller one. |
| Tests | Rust rule tests stay. Tests that fly the car need a native link to the C++ car (step 4). One new native against wasm test. | Every Rust test is rewritten in C++ or checked against values exported from Rust, then the Rust originals are deleted. |
| Viewer | Each stage worker loads both modules. Every car's command and state cross JavaScript each step; the copy cost is not measured. | Each stage worker loads one module, with no per-step crossing. |
| Crowd view | Replays a recording and runs no physics: record it again. | The same. |
| Training | Uses the path training already tests (`world/external.rs`). | Training moves to the C++ rules, a change to everything it scores. |
| Moments server | Links the C++ car natively, which needs `unsafe` in one Rust crate. | Rewritten in C++, or calls C++ through the same kind of link. |

**Why (a):** the game and training keep one set of rules, so they agree by construction. The path exists: a test feeds Rapier's state through it and requires bit-identical results. (b) rewrites the rules that training scores with, while training is running.

**What it costs:** a second wasm module, probably a larger download than (b), a ray caster for the ground queries and a small `unsafe` crate. Step 2 measures the car module; if it leaves too little of the download limit for the Rust rules, decide again before building further.

### How one physics step runs in (a)

1. TypeScript calls Rust: the input goes in, a command row comes out (the controller runs inside on control steps).
2. TypeScript calls C++: the command row goes in, a state row comes out.
3. TypeScript calls Rust: the state row goes in, and the event, crash and course rules run.

At start-up the page compares the two modules' field lists, as Python does. A C++ error (the simulation diverges, or too many contacts) reaches the player as a message and a respawn. A MuJoCo abort ends the module, so the page asks for a reload.

## Ground queries

Height, terrain probes, the forecast and the landing view still answer from Rapier (`car_state.rs`, `forecast.rs`).

**Replace them with a small ray caster in Rust** (`crates/nl-sim/src/ground.rs`) over the ground plane and the course's shapes, the same shapes MuJoCo collides with.

- `mj_ray` was rejected. One landing view casts up to about 400 rays (`forecast.rs`: 12 s in 1/30 s samples, then 4 edges of 6 m in 0.5 m steps), at 60 Hz. In (a) each ray would leave the Rust module, cross JavaScript and enter the C++ one.
- `mj_ray` stays the test's reference: an existing check already compares heights and probes with it to 1 mm (ADR-004).
- A ray that starts inside a solid must report distance 0, which `forecast.rs` relies on. `mj_ray` in MuJoCo 4.2.0 reports the exit distance instead.
- `parry3d`, Rapier's collision library, is not used, so that removing Rapier removes it too.
- Only worlds flown by MuJoCo use the new caster. Rapier worlds keep their queries until step 12.

## Native against wasm test

**A tolerance, not bit-identical.** With one shared maths library, 35 tests of an earlier car matched bit for bit on Mac and web; without it, flat ground differed from step 92, within 1e-12 m over 20 s (task card; [tracks](../research/cpp-tracks.md) records the method). Training uses the prebuilt MuJoCo library, whose maths calls cannot be redirected. Sharing maths would mean training on our own MuJoCo build, which changes its results and breaks the fingerprint rule.

**Flights:** the fingerprint's flights (`FLIGHTS` in `python/ninelives/physics_fingerprint.py`), one 20 s flat drive (2,400 steps), and from step 5 one drive over each course piece.

**Method:** a Python script flies them on the training build and writes each step's command row, state row and events into `build/`. A Node test (`web/tests-node/native/native-vs-wasm.test.mjs`) flies the same starts and inputs in wasm, through the same three calls as the page (a test-only entry sets a flight's start, car, wind and throttles), and compares all three at every step.

| Compared at every step | Limit |
|---|---|
| Position, suspension | 1 mm |
| Linear velocity | 0.01 m/s |
| Rotation | 0.001 rad |
| Angular velocity | 0.01 rad/s |
| Air in the tank | 0.001 kg |
| Throttle commands, valve openings | 1e-6 |
| Wheel contacts, body contact count, roof and solid flags | equal |
| Events and crash cause | equal, on the same step |

**Whole episodes, from step 7:** the flights above set the throttles, so no controller runs. A second part of the same test flies the Hybrid with the shipped policy: Stage A and Stage F, seeds 0 to 29 of each, realistic mode, no randomization. The native rows come from `python -m ninelives.eval --simulator mujoco --controller hybrid --episodes 30 --stage A --out build/native-vs-wasm` (and `--stage F`); the Node test flies the same seeds in a `Crowd` on the car module and reads `results_json`.

| Compared for every episode | Limit |
|---|---|
| `seed`, `success`, `saves`, `crash_cause`, `hard_landings`, `preset`, `strength`, `spin_axis` | equal |
| `duration_s`, `settle_time_s` | 1/120 s, one physics step |
| `air_used_kg`, `air_used_in_saves_kg`, `air_left_kg` | 0.001 kg |
| `peak_tilt_deg`, `landing_heading_error_deg` | 0.001 rad (0.057 degrees) |
| `touchdown_spin_rad_s` | 0.01 rad/s |
| `touchdown_fall_m_s` | 0.01 m/s |
| `speed_kept` | 0.01 |

Numbers are compared as 32-bit floats, and a value missing on one side must be missing on both.

All these limits are proposals; none has been measured on today's car. 1 mm follows the height check in ADR-004: far above the 1e-12 m seen before and the rounding of a 32-bit row, far below anything a player sees. The equal events are the strict part, since a crash rule is an exact threshold. The test prints the largest difference of each field. A limit is loosened only with a written reason. If an event or an "equal" field differs and no bug explains it, the step stops and the owner decides; no limit is loosened and no flight or episode is dropped without that decision.

**Where it runs:** `npm run test:native`, as a new step `native-vs-wasm` in `scripts/check.sh`. The test has a folder of its own because `npm run test:wasm` runs `tests-node/*.test.mjs`, in `web-checks`, which builds neither Python module. It never skips: with the rows or the car module missing, it fails and names the step that makes them. The rows are never committed, because native results differ by platform. Browsers all run the same wasm, so the web build agrees with itself.

- **CI:** in `cpp-test` (the `mujoco` group), which already builds the two Python modules that write the rows. It adds the [car module](#githubs-checks), Node and the rules' wasm. `cpp-test` took 141 s with full caches; the added time is not measured. If it goes over 4.5 minutes, the test needs a job of its own and the owner's choice of where that fits: a push with images already uses all 20 places.
- **This Mac:** `scripts/check.sh` runs it for a change that would run it on GitHub, after the parts have finished, because the `python` part rebuilds the module that writes the rows.

## GitHub's checks

[CONTRIBUTING.md](../../CONTRIBUTING.md) sets the limits: with full caches a job takes at most about 4.5 minutes, and at most 20 jobs run at once. The jobs named `rust`, `python`, `mujoco`, `web` and `docker` only gather results; the work is in the jobs under them. `python/tests/test_check_script.py` holds the job list, each job's steps and these rules, so it changes with every job or path below.

**The car module is built once a run**, by a new job, `car-module`. From step 6, 11 jobs use it: `cpp-test`, `web-checks`, the 8 `web-e2e` shards and `web-size`.

- It restores the module from a cache keyed by everything it is built from: `cpp/` (which pins MuJoCo), the Emscripten version, the build script and `scripts/check.sh`. On a miss it builds it. MuJoCo's own build is cached apart, by its version and the compiler, so a change to `cpp/` does not rebuild MuJoCo.
- It hands the module to the run's other jobs as an artifact, and they `need` it. A cache alone is not enough: pull requests write none, so after a change to `cpp/` each of the 11 would build MuJoCo.
- One of the waiting jobs takes its place, so no more jobs run at once.

**The cost is time, none of it measured.** The jobs that need the module start later by what `car-module` takes, even with full caches. Step 2 measures that job cold and warm. Step 6 measures the whole run, which took 258 s with full caches before this move. If a push with full caches then takes over 5 minutes, the owner chooses what gives.

## Files that use Rapier

Every file in `crates/` that these searches print, at the commit this ADR was written on, is in a table below:

```bash
# Direct use (first table)
git grep -l -E "rapier3d|to_rapier|PhysicsWorld|FloorNormalHook" -- crates Cargo.toml
# Every mention: a file in crates/ found here and by no other search only names Rapier (second table)
git grep -l -i rapier -- crates Cargo.toml web
# Every way in through calls (third table): a world is also built by controllers
# (`for_vehicle`), crowds, whole episodes and moments
git grep -l -w -E "World|Episode|TrainingEnv|MujocoEpisodes|PlayMoment|Crowd|Game|for_vehicle|from_configs|build_controller|run_episode|run_episode_on_course|step_episode|fly_moment|run_golden_trace|new_world|new_world_in|all_drops|eval_episodes|drop_test|chassis_pose" -- 'crates/*.rs'
# Web importers of the wasm, and browser tests that open a page that runs it
git grep -l -E "wasm/nl_wasm|load-wasm" -- web ':!web/package-lock.json'
git grep -l -E "goto\('/(\?|viewer\.html|')" -- web/tests
```

The Rust list was cross-checked by logging every Rapier world built during `cargo test --workspace`. The one other file on those call stacks, `crates/nl-moments/src/lib.rs`, only passes requests to the judge. Those tests do not run the examples, the Python module or the wasm exports, which were checked by reading.

`Cargo.lock` also lists `rapier3d` and `parry3d`; both leave it in step 12.

### Direct use

`maths` means the file uses Rapier only for its vector and rotation types, which become `glam`'s (the maths library under Rapier).

| File | What replaces it |
|---|---|
| `Cargo.toml`, `crates/nl-sim/Cargo.toml` | `rapier3d` out, `glam` in |
| `crates/nl-sim/src/world.rs` | Rapier's world becomes a small struct of the car's pose and velocities |
| `crates/nl-sim/src/world/external.rs` | The only step path |
| `crates/nl-sim/src/car.rs` | The raycast vehicle and its forces are deleted (`cpp/` does them); the file keeps the state the rules and renderer read |
| `crates/nl-sim/src/car_state.rs` | Height and probes from `ground.rs`; mass and inertia from the vehicle config, checked against the values PD gets today |
| `crates/nl-sim/src/forecast.rs` | `ground.rs` |
| `crates/nl-sim/src/course_build.rs` | Collider building is deleted; the shapes stay for drawing, MuJoCo and ground queries |
| `crates/nl-sim/src/contacts.rs` | Reading Rapier's contacts is deleted; the sampled contacts stay |
| `crates/nl-sim/src/floor_hook.rs` | Deleted (a fix for Rapier's floor contacts) |
| `crates/nl-sim/src/diagnostics.rs` | Rapier's wheel-ray readouts are deleted |
| `crates/nl-sim/src/checkpoint.rs`, `g_load.rs` | Read the car struct instead of a Rapier body |
| `crates/nl-sim/src/actuator_model.rs`, `chaos.rs`, `conventions.rs`, `course_solids.rs`, `course_triggers.rs`, `driver_bot.rs`, `scenarios.rs`, `stage_start.rs`, `thrusters.rs` | maths |
| `crates/nl-sim/src/external_tests.rs` | Deleted: it compares with the Rapier path |
| `crates/nl-sim/tests/actuator_trace.rs` | The tyre roll share becomes a constant; the trace stays as a fixture for `cpp/tests/test_trace.cpp` |
| `crates/nl-sim/tests/arena.rs`, `course.rs`, `events.rs`, `playground.rs`, `thruster_signs_in_flight.rs` | maths, and `nl-mujoco` (step 4) where they drive |

### Comments or settings text only

`crates/nl-control/tests/gauntlet.rs`, `crates/nl-sim/src/course.rs`, `course_mesh.rs`, `vehicle_config.rs`, `crates/nl-sim/tests/car_state.rs`: reword in step 12. `crates/nl-sim/tests/golden/vehicle.toml` is a frozen fixture; it goes with the golden trace, with the owner's approval.

### Through calls into `nl-sim` and `nl-control`

These run Rapier by calling those crates. "Flies" means it steps the physics, so it needs the native car (`nl-mujoco`) in step 12.

| Files | What replaces it |
|---|---|
| `crates/nl-wasm/src/lib.rs` | `tick` splits into the two halves above; `golden_trace_hash` goes |
| `crates/nl-wasm/src/course.rs` | Also hands the course's solids to the C++ car |
| `crates/nl-wasm/src/crowd.rs` | Uses `Episode`'s external step, one command and row per car; its tests fly |
| `crates/nl-wasm/src/eval.rs` | Deleted in step 12: `eval_episodes` flies whole episodes inside Rust, which cannot call the car module. The whole-episode check above replaces what it tested |
| `crates/nl-wasm/examples/crowd_bench.rs`, `viewer_rates.rs` | Flies |
| `crates/nl-wasm/src/moment.rs` | Same code; moments name the engine (step 8); its tests fly |
| `crates/nl-moments/src/judge.rs` | Flies on the native car (step 8) |
| `crates/nl-moments/src/api.rs`, `store.rs`, `crates/nl-moments/tests/api.rs` | Same code; old moments are counted as old physics |
| `crates/nl-control/src/moment.rs` | `fly_moment` takes the engine from its caller |
| `crates/nl-control/src/eval.rs` | `step_episode` takes the engine from its caller. Flies |
| `crates/nl-control/src/lib.rs`, `pd.rs`, `stunt.rs` | No change: they read `World`, which answers from the car struct and `ground.rs`. `Pd::for_vehicle` builds a world only to read the car's mass, inertia and pushes |
| `crates/nl-control/tests/`: `actuator_allocation.rs`, `driving_stages.rs`, `eval.rs`, `flip_plates.rs`, `flip_recovery.rs`, `gauntlet.rs`, `obstacle_cases/mod.rs`, `obstacle_landings.rs`, `pd.rs`, `playground_stunts.rs`, `policy_envelope.rs`, `stunt.rs`, `stunt_chain.rs`, `stunt_flight.rs`, `survival.rs` | Flies |
| `crates/nl-control/examples/eval.rs`, `obstacle_landings.rs`, `speed_sweep/main.rs`, `stunt_budget.rs` | Flies; delete those that only studied Rapier |
| `crates/nl-practice/src/cases.rs`, `learner.rs`, `pilot.rs`, `crates/nl-practice/examples/practice_gain/crashes.rs`, `crates/nl-practice/examples/practice_gain/main.rs` | Flies |
| `crates/nl-py/src/batched_sim.rs`, `env_slot.rs` | The Rapier batch is deleted; MuJoCo training is the only one |
| `crates/nl-py/src/eval.rs`, `hybrid_pd.rs`, `lib.rs`, `mujoco_episodes.rs` | Rapier paths deleted, the rest unchanged |
| `crates/nl-py/src/play.rs` | Flies play moments on MuJoCo (step 8) |
| `crates/nl-sim/src/`: `driving_stages.rs`, `episode.rs`, `flight_stage.rs`, `obs.rs`, `play_moment.rs`, `randomization.rs`, `training.rs`, `traversal.rs`, `wind.rs` | Same rules on the car struct; `World::step` is gone |
| `crates/nl-sim/src/golden_trace.rs`, `crates/nl-sim/examples/golden_trace.rs` | Replaced by the native against wasm test |
| `crates/nl-sim/examples/`: `drive.rs`, `drive_feel.rs`, `drive_target.rs`, `suspension_load.rs` | Flies; delete those that only studied Rapier |
| `crates/nl-sim/tests/`: `actuator_model.rs`, `bump_stop.rs`, `car_state.rs`, `common/mod.rs`, `course_for_stage.rs`, `course_triggers.rs`, `determinism.rs`, `driver_bot.rs`, `driving.rs`, `driving_stages.rs`, `episode.rs`, `flight_stage.rs`, `flips.rs`, `g_load.rs`, `half_loop.rs`, `obs.rs`, `obstacle_climb.rs`, `randomization.rs`, `randomization_signs.rs`, `respawn.rs`, `roadster_drive.rs`, `tank_and_hop.rs`, `thruster_interlock.rs`, `thruster_signs.rs`, `training.rs`, `traversal.rs`, `widening.rs`, `wind.rs` | Flies. A test of Rapier's own behaviour is rewritten against physics or deleted, never tuned to Rapier's numbers |
| Builds a world or places the car, never steps it: `crates/nl-control/src/controller_kind.rs`, `residual.rs`, `crates/nl-control/tests/allocation.rs`, `hybrid_gate_config.rs`, `stuck_nozzle.rs`, `crates/nl-py/src/pd.rs`, `crates/nl-sim/tests/forecast.rs`, `scenarios.rs` | No native car needed: the car's figures come from the vehicle config, queries from `ground.rs` |
| Found by name only, they build no world: `crates/nl-control/src/config.rs`, `envelope.rs`, `hybrid.rs`, `crates/nl-sim/src/events.rs`, `modes.rs`, `play_starts.rs` | No change |

### Web

No web source imports Rapier. It arrives inside `web/src/wasm/nl_wasm.js` (generated, not committed).

| Files | What replaces it |
|---|---|
| `web/src/game/main.ts`, `world.ts`, `frame-steps.ts` | Load the car module and drive the three calls; place the car on drop test, course and restart |
| `web/src/viewer/stage-worker.ts`, `arena-choice.ts` | Load both modules; step the crowd through them |
| `web/src/wasm-bridge/layout-check.ts` | Also compares the row layouts of the two modules |
| `web/src/game/hud-parts.ts`, `out-of-bounds.ts`, `web/src/ui/hud.ts`, `toasts.ts`, `web/src/viewer/stage-panel.ts`, `web/src/wasm-bridge/hud-values.ts`, `policy.ts`, `sim-events.ts` | No change: `Game` and `Crowd` keep these names and layouts |
| `web/tests-node/load-wasm.mjs` | Loads both modules |
| `web/tests-node/golden-trace.test.mjs` | Replaced by `native/native-vs-wasm.test.mjs` |
| `web/tests-node/`: `controllers.test.mjs`, `course.test.mjs`, `crowd.test.mjs`, `game-api.test.mjs`, `play-moment.test.mjs`, `share-menu.test.mjs`, `stunt-game.test.mjs` | Drive the car module too; expected values come from MuJoCo |
| `web/tests-node/policy.test.mjs` | Its drop tests drive the car module too. Its last test compares 30 AI episodes from `eval_episodes` bit for bit with a Rapier result (`results/eval_ai_A_realistic.json`): deleted in step 12, after the whole-episode check has run beside it since step 7. The result file stays as a record |
| `web/tests-node/`: `crowd-grid.test.mjs`, `hud-zones.test.mjs`, `out-of-bounds.test.mjs`, `text-audit.test.mjs`, `thruster-visuals.test.mjs`, `toasts.test.mjs`, `vehicles.test.mjs` | No change of their own: they use constants, the policy text or a `Game` that never steps. The loader changes under them |
| `web/tests/`: `course.spec.ts`, `hud.spec.ts`, `smoke.spec.ts`, `stunt-multi.spec.ts`, `touch.spec.ts`, `ui-polish.spec.ts`, `viewer.spec.ts`, `viewer-landscape.spec.ts`, `viewer-layout.spec.ts`, `watch-training.spec.ts` | Run on both modules from step 10; waits and physics expectations are measured again on MuJoCo |
| `web/tests/sharing.spec.ts` | Runs on both modules; new moment hash |
| `web/tests/runs.spec.ts` | No change: it tests recordings |
| `web/scripts/make-crowd-sample.mjs`, `choose-showcase-seeds.mjs`, `measure-tick.mjs` | Drive both modules; `public/crowd/sample.json` is recorded again |
| `web/scripts/measure-mujoco-browser.mjs` | Drop the comparison with the Rapier build |
| `web/package-lock.json` | No change: `rapier3d-compat` is a dependency of `@types/three`, not the game's |

`crowd.html` replays `public/crowd/sample.json` and the run pages replay recordings; neither runs physics.

## What must be installed

For the owner to approve. Nothing was installed for this plan.

| Item | Version | Needed on | Now |
|---|---|---|---|
| Emscripten | 7.0.0 | Mac, CI `car-module` job, game `Dockerfile` | On this Mac (`/opt/homebrew/bin/emcc`, "7.0.0-git"). Not in CI or Docker; check that a pinned 7.0.0 release and image exist |
| MuJoCo source | 4.2.0, pinned by hash | Everywhere Emscripten is | Only the prebuilt library (Python) and npm module are here. Neither can hold our C++ car in wasm |
| What MuJoCo's build downloads | As MuJoCo 4.2.0 pins them: libccd, qhull, tinyxml2, tinyobjloader, miniz, lodepng (the earlier web build linked these) | The same places | Not here |
| MuJoCo Linux library | 4.2.0 | Moments server image; CI `rust-checks` and `rust-control` jobs from step 4, from the Python venv as `cpp-test` has it | Not in them |
| CMake 3.25+, a C++20 compiler | as `cpp/CMakeLists.txt` | Moments image, game image, CI `car-module`, `rust-checks` and `rust-control` jobs | On this Mac and GitHub's runners |
| Debian base for the moments image | `bookworm`, replacing `alpine` | `deploy/moments.Dockerfile` | MuJoCo 4.2.0 on PyPI has glibc Linux, macOS and Windows builds, none for Alpine's musl |
| `glam` as a direct dependency | 0.33.12, which Rapier already uses, with its `libm` feature (same bits native and in wasm) | `crates/nl-sim` | Already downloaded |
| Playwright WebKit (optional) | matching Playwright 1.64.1 | Mac, to test Safari's engine | Not installed |

CI also gains `actions/download-artifact`, GitHub's own, for the car module. No new npm package, Rust crate from crates.io (other than `glam`) or server-side wasm runtime.

## Checks used by the steps

**F, the fingerprint** (both cars; build `ninelives_sim` with the wheel lines in `scripts/check.sh`, never `maturin develop`):

```bash
export PYTHONPATH=$PWD/target/pymod/mod:$PWD/build/cpp/python:$PWD/python
for car in current reported; do
  python -m ninelives.physics_fingerprint --car $car --save /tmp/$car.json   # before
done
# make the change, rebuild cpp/ and ninelives_sim
for car in current reported; do
  python -m ninelives.physics_fingerprint --car $car --compare /tmp/$car.json   # must print "same"
done
```

**E, what the fingerprint does not cover** (observations, controllers, ground queries). Run before and after, then compare:

```bash
for stage in A D F; do for c in pd hybrid; do
  python -m ninelives.eval --simulator mujoco --controller $c --stage $stage --out /tmp/eval-before
done; done
# after the change, the same with --out /tmp/eval-after
diff -r -x '*.json' /tmp/eval-before /tmp/eval-after   # no output
```

**R, Rapier training** (still the default): `cargo test --workspace --locked` passes with `crates/nl-sim/tests/golden` unchanged. The golden hash includes the world's snapshot, so a new serialized field in `World` changes it: keep new fields out of the snapshot (`serde(skip)`) or ask the owner before recording it again.

## Steps

Each step needs the ones before it, except step 9, which needs only step 1. Sizes: **small** is a few files in one language, **medium** crosses two parts of the repo, **large** changes many files or needs new measurements of the physics. Each step is its own change. Undo is reverting that change unless stated.

### 1. Phone baseline (small)

- **Do:** a `?perf` switch that opens the F3 overlay (a phone has no F3) on the game and viewer, with physics steps a second added to it; the bench judges a phone against 30 (29, allowing 1 for counting, as it does 59). Then a person runs the [phone test](#phone-test) on today's game.
- **Files:** `web/src/ui/perf-overlay.ts`, `web/src/game/main.ts`, `web/src/viewer/main.ts`, `web/bench/limits.ts`, their tests.
- **Training code:** no. **Fingerprint:** nothing it reads changes.
- **Done:** overlay and limit tests pass; the phone numbers are in `results/`.

### 2. The car in wasm, and the native test (large: a new build of MuJoCo)

- **Do:** build MuJoCo 4.2.0 and `ninelives_core` with Emscripten; add a single-threaded web entry over `Simulator`; move the row writing out of `batch.cpp` so both use one copy; let CMake skip the recorder, protobuf, zstd and Python, and take MuJoCo from a folder. Add the [native against wasm test](#native-against-wasm-test) and the [`car-module` job](#githubs-checks), which `cpp-test` needs.
- **Files:** `cpp/CMakeLists.txt`, `cpp/web/`, a new row source, `cpp/src/batch.cpp`, the test's entry in `crates/nl-wasm`, `web/scripts/`, `web/package.json`, the test, its rows script in `python/ninelives/`, `scripts/check.sh` (the `car-module-build` and `native-vs-wasm` steps; a change to `web/tests-node/native/` runs the `mujoco` jobs), `.github/workflows/ci.yml`, `.github/actions/setup-emscripten/`, `python/tests/test_check_script.py`, `CONTRIBUTING.md`.
- **Training code:** yes (`batch.cpp`, CMake). **Fingerprint:** F.
- **Done:** the test passes; the module's gzipped size, the time per step with the copy, and the times of `car-module` (cold and warm) and `cpp-test` are measured and written down.

### 3. Ground queries (medium)

- **Do:** `ground.rs`, chosen when a world is built for MuJoCo.
- **Files:** `crates/nl-sim/src/ground.rs`, `car_state.rs`, `forecast.rs`, `world.rs`, `crates/nl-py/src/mujoco_episodes.rs`.
- **Training code:** yes: observations and PD's landing view. **Fingerprint:** F, E and R. If E differs, stop: show the owner the differing runs and the query differences (each within 1 mm), and merge only if accepted.
- **Done:** heights, probes and the landing view's rays agree with `mj_ray` within 1 mm over every course MuJoCo loads; a ray from inside a solid reports 0.

### 4. Game features on the external path (large: many features the path lacks)

- **Do:** what `World::step` does and the external path does not:
  - respawn, the Reset button, the drop test and restart place the C++ car; a crashed car is not stepped;
  - switching mode and refilling the tank mid-game;
  - snapshot and restore of the C++ state (`mj_getState` with `mjSTATE_INTEGRATION`, plus valves, tank, gusts, steering and roll correction);
  - the state row gains wheel spin, steering angle and wind, for the wheels and the wind display, which the Rust world no longer updates;
  - a new crate, `nl-mujoco`, links the C++ car natively so Rust tests can fly it. It holds all the `unsafe`, with its own lint table, since the workspace forbids it. **The owner approves this.**
- **Files:** `crates/nl-sim/src/world.rs`, `world/external.rs`, `car.rs`, `crates/nl-mujoco/`, `cpp/include/ninelives/simulator.hpp`, `batch.hpp`, `cpp/src/`, `python/ninelives/mujoco_batch.py`, `.github/workflows/ci.yml` (`rust-checks` and `rust-control` set up Python for MuJoCo), `scripts/check.sh` (`cpp/` and `assets/` changes now run the `rust` jobs), `python/tests/test_check_script.py`.
- **Training code:** yes. **Fingerprint:** F, E and R.
- **Done:** each feature has a test on the MuJoCo car; bad rows are refused with a message; both Rust jobs are timed against 4.5 minutes (`rust-control` took 192 s before).

### 5. Course pieces (large: physics to measure)

- **Do:** corkscrews, half loops and floor gaps, which MuJoCo refuses today (`course_solids.rs`). The playground has 5 corkscrews and a half loop, the gauntlet a gap. A gap needs a floor of boxes in place of the ground plane, only on courses that have one. Throw the car at every piece under the [hard hits](../research/hard-hits.md) rules, including ramps and bumps, where only 21 of 24 and 6 of 24 hits passed. For a piece that fails, the owner chooses: change its shape, take it off the course, or keep it and accept the listed hits. Contact settings shared with today's cars are not changed, and nor are Stage D's draw weights: a piece admitted for the game is not thereby added to training.
- **Files:** `crates/nl-sim/src/course_solids.rs`, `course_mesh.rs`, `cpp/src/car_model.cpp`, `cpp/hard_hits/`, `results/hard_hits.json`, `docs/research/hard-hits.md`.
- **Training code:** yes (course solids and model building). **Fingerprint:** F and E.
- **Done:** every shipped course loads; each piece has a hard-hit result and a recorded decision; the native test drives each.

### 6. The game behind a switch (medium)

- **Do:** `?physics=mujoco` runs the three-call loop; the default stays Rapier. The C++ module is fetched only with the switch. Sharing moments is off with the switch until step 8. `report-wasm-size.mjs` reports the total. The production-build test in `mujoco-bench.test.mjs`, which requires exactly one wasm file and no "mujoco" text, changes to require the two game modules (the car's is `nl_car`) and to bar only the bench page and the `@mujoco` npm package.
- **Files:** `crates/nl-wasm/src/lib.rs`, `course.rs`, `web/src/game/`, `web/src/wasm-bridge/`, `web/scripts/report-wasm-size.mjs`, `web/tests-node/mujoco-bench.test.mjs`, tests. The web jobs now [need `car-module`](#githubs-checks): `.github/workflows/ci.yml`, `scripts/check.sh` (the local `web` part builds the module; `cpp/` and `assets/` changes run the web jobs; `web/src/wasm-bridge/`, which holds the three calls the native test imports, runs the `mujoco` jobs), `python/tests/test_check_script.py` (its count of jobs at once must allow several to wait for one), `CONTRIBUTING.md`.
- **Training code:** no (what `nl-sim` needs is done in step 4). **Fingerprint:** F.
- **Done:** the game's Node and browser tests pass with the switch; the phone test passes or its failures are recorded; the download and the time of a whole CI run are measured.

### 7. Viewer and crowd view (medium)

- **Do:** stage workers step crowds on the C++ car; record the crowd sample again; add the [whole-episode check](#native-against-wasm-test). A crowd's Stage D course follows MuJoCo's piece weights and step 5's decisions. The car's 1 MiB arena makes 64 cars in a worker 64 MiB and all 320 cars 320 MiB of arena alone (arithmetic, not measured): measure the heap, and fly fewer cars on a phone if it does not fit.
- **Files:** `crates/nl-wasm/src/crowd.rs`, `web/src/viewer/`, `web/scripts/make-crowd-sample.mjs`, `web/public/crowd/sample.json`, `web/tests-node/native/native-vs-wasm.test.mjs` and its rows script.
- **Training code:** no. **Fingerprint:** F.
- **Done:** the whole-episode check passes; viewer frames and memory are measured on a computer and a phone, and `cpp-test` is timed again with the 60 episodes.

### 8. Moments server (medium)

- **Do:** `nl-moments` judges through `nl-mujoco`, the build training uses, so "useful to train on" is judged in training's physics. Running wasm on the server was rejected: it needs a wasm runtime and a second copy of the TypeScript loop, to judge in physics training does not use. A moment's `physics_hash` also covers the engine's name and version, so Rapier moments count as old physics, which the store already handles. This is a moment-only hash in `play_moment.rs`, built on the shared one; `provenance::physics_hash` does not change, so eval and practice reports keep their values. `ninelives_sim` then links the C++ car, so the Rust module's cache key (`.github/actions/module-cache-keys`) gains `cpp/`, or `pytest` would restore a stale module. The moments image's cached `deps` stage gets CMake, the compiler and MuJoCo. It is deployed with step 10, not before: until then players send Rapier moments.
- **Files:** `crates/nl-moments/`, `crates/nl-control/src/moment.rs`, `crates/nl-sim/src/play_moment.rs`, `crates/nl-py/src/play.rs`, `python/ninelives/eval_play.py`, `deploy/moments.Dockerfile`, `.github/actions/module-cache-keys/`, `scripts/check.sh` (`cpp/CMakeLists.txt` now shapes an image, so it runs `docker`), `python/tests/test_check_script.py`, `docs/DEPLOY-MOMENTS.md`, `docs/contracts/play-moments.md`.
- **Training code:** yes (play moments in eval). **Fingerprint:** F and R.
- **Done:** the server's tests and the Docker smoke test pass; a Rapier moment is refused with a message.

### 9. Slower devices (small; needs only step 1)

- **Do:** the game measures 60-frame windows against 30 on a phone and 60 on a computer (allowing 1). Below it, step down one level and measure again: pixel ratio to 1, then 0.75, then no shadows. A phone still below 30 at the lowest level then shows "This game runs best on a computer", which can be dismissed; the game goes on. It never steps back up. Physics stays at 120 steps a second: 30 frames a second needs 4 a frame and the loop allows 8 (`game-loop.ts`).
- **Files:** `web/src/viewer/adaptive-quality.ts` (moved to `shared/`), `web/src/render/scene.ts`, `web/src/game/main.ts`, `web/src/ui/`, tests.
- **Training code:** no. **Fingerprint:** nothing it reads changes.
- **Done:** tests cover each level, both limits and the message; checked on a slow phone.

### 10. MuJoCo as the default (medium: build and deploy)

- **Do:** default to MuJoCo, with `?physics=rapier` to go back. The game image gets Emscripten, `cpp/` and `assets/`, with Emscripten and the MuJoCo build in its cached `deps` stage. Deploy the game and moments server together. The limit of 2.5 MB gzipped applies to all the wasm and the car module's loader that one page load downloads. Until step 12 the Rust module still holds Rapier: if the total is over, the owner chooses between waiting for a Rapier-free web build and accepting it until step 12.
- **The AI:** the shipped policy was trained on Rapier. On MuJoCo the shipped Hybrid lands 75.1% on Stage A to PD's 75.9%, and 37.6% on Stage F to PD's 25.0% (ADR-004). This step does not wait for a new one; the pages say which physics trained it.
- **Files:** `web/src/game/`, `web/src/viewer/`, `Dockerfile`, `deploy/`, `.github/workflows/ci.yml`, `scripts/check.sh` (what shapes the car module's build runs `docker`), `python/tests/test_check_script.py`, `SPEC.md`, `docs/TECHNICAL.md`, `README.md`.
- **Training code:** no. **Fingerprint:** F. **Undo:** switch the default back.
- **Done:** all web tests pass on the default; the phone test passes or its failures are recorded; the game image is timed cold and warm.

### 11. Phone test again (small; after the card "Ship the chosen AI into the game")

The car, air and tyres change with that card, so the earlier numbers no longer describe the game. Run the [phone test](#phone-test) again. **Training code:** no. **Fingerprint:** nothing it reads changes. **Done:** new numbers in `results/`.

### 12. Remove Rapier, last (large; after step 10 and the MuJoCo-trained policy ships)

- **Do:** the tables above. Python's default `simulator` becomes `mujoco`. The golden trace is replaced, with the owner's approval. `eval_episodes` and the Rapier comparison in `policy.test.mjs` go.
- **Files:** those in the tables, plus `python/`, `configs/*.toml` comments and the docs.
- **Training code:** yes. **Fingerprint:** F and E, on MuJoCo. R ends here.
- **Done:** the first two searches above (direct use and every mention) find nothing outside history and records; all checks pass.

Only steps 11 and 12 wait for other cards.

## Phone test

Needs a computer and a phone on the same network. Others on that network can reach the servers while they run.

1. In `web/`: `npm ci`, then `npm run wasm:release`. From step 6 also run `scripts/check.sh --step car-module-build`.
2. Bench: `npx vite --host`. On the phone open `http://<the Network address Vite prints>:5173/bench/`.
3. Write down the phone model, system, browser and version, then load time, frames a second, frame work (p95), steps a second and memory **as each appears**: the 64-car run may run out of memory and close the tab. Stop the server with Ctrl-C.
4. The real game has rules, tracks and drawing the bench lacks: `npx vite build && npx vite preview --host`, then open `http://<address>:4173/?play&perf` (the playground). Drive for 60 s. Record frames a second, steps a second, ms per tick and ms per frame, and the lowest frames seen.
5. The same on `?play&world=flat&perf`, then `/viewer.html?perf`. From step 6, repeat 4 and 5 with `&physics=mujoco`.
6. Stop the server, then run `npm run wasm` to put the debug build back.

**Pass:** at least 30 frames a second on a phone and 60 on a computer, with 120 physics steps a second. A fail is recorded, not hidden: step 9 handles it and the move goes on.

## Room for the new air, tyres and 25 obstacles

None of the three has a design yet, so none has a cost. What is known, from flat ground without rules or tracks unless said:

| | Room now | Where it enters | Measure |
|---|---|---|---|
| Size | 2.5 MB less both modules, neither yet measured. Using today's Rust module (1.10 MB, with Rapier) and the earlier custom build (1.27 MB) leaves 0.13 MB; using the npm module (1.71 MB) is 0.31 MB over | Air and tyres add code; obstacles are course data plus any new shape code | The total at steps 2, 6 and with each addition |
| Speed | 15,718 `mj_step`s a second for one car on a 4x-slowed main thread, against 120 needed. The earlier playground build took 11 to 83 µs a tick as wasm | Obstacles add geoms and contacts and ground-query work; tyres change contact work | Time per tick on the playground, on a phone; course build time (75 to 83 ms then, 663 geoms) |
| Memory | 1 MiB arena a car; a course with solids used at most 62,088 bytes in 3,000 violent drops ([TECHNICAL 7.1](../TECHNICAL.md)) | Obstacles raise contacts: a car holds 32 body contacts and 25 have been reached | Arena and contact peaks with all 25; web heap with a full crowd |

Air and tyres change the physics on purpose, so they change the fingerprint. They are their own cards, never part of a step here. New obstacles go in after step 5, each with its hard-hit result.

## Risks

- **Download size** is the largest unknown. Step 2 measures the car module first.
- **CI may get slower than its limits** with the C++ car's builds. Steps 2, 4, 6, 7 and 10 measure it.
- **A course piece may not pass** hard hits, and the playground then changes (step 5).
- **The tolerance may be too tight** over contacts, where a tiny difference can grow. Step 2 shows it early.
- **The first game on MuJoCo flies a Rapier-trained AI** until the trained-on-MuJoCo policy ships.

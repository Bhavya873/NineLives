# ADR-004: A MuJoCo simulator of the car, in C++

**Status:** Accepted
**Date:** 2026-12-30
**Deciders:** Bhavya Modi (owner)
**Amends:** ADR-001 (Rapier is no longer the only physics)

## Direction and rule (2026-12-30)
- **Direction:** MuJoCo will run training, evals and the browser game. Rapier will be removed, last.
- **Not true yet:** the live game still runs Rapier. `simulator` still defaults to `rapier`. MuJoCo training and evals cover Stages A to F. `models/policy.json` was trained in Rapier.
- **Rule:** MuJoCo is judged against physics, never tuned to match Rapier. Build nothing new on Rapier. Old results stay, marked with the engine that made them.

## Context
The project's goal is now a full simulator of the car, built the way humanoid robots are trained: a URDF, MuJoCo physics, many cars trained at once. It also asked for a check in a second physics engine; the direction above replaces that part. ADR-001 gave the project one Rust core on Rapier, which the game and the shipped policy still use.

## Decision
Build the MuJoCo simulator in C++20 in `cpp/`, on MuJoCo's C API, and use it from Python through a thin pybind11 module (`ninelives_mujoco`). It loads `assets/car/car.urdf`, adds a free joint, ground, thruster actuators and sensors, and applies the game's rules (valve lag, air, drag, wind, tyre grip, bump stop, drive, brake, steering) in the order of `nl-sim`. Every number comes from the existing configs.

- **Why MuJoCo:** it is what robot-learning work trains in. It reads the URDF, has actuators and sensors built in, and models the wheels as real bodies.
- **Why C++:** MuJoCo's native interface is C, so C++ reaches all of it with no binding layer in between, and owns its objects safely with RAII. The core has no Python, threads or file access, so it can be built for the browser.
- **Why Rapier stayed for the game (decided 2026-12-30, replaced the same day by the direction above):** the game, its golden trace and the shipped policy were built on it, it is bit-identical natively and in wasm (ADR-001), and MuJoCo failed 9 of 30 track and drop tests measured on 2026-12-30 (`../plans/cpp-migration.md`).

## Cost
- **Two engines.** The thruster, tank, drag and driving rules now exist twice. A change to one must be made in both. CI compares only the valve lag and air use (`crates/nl-sim/tests/actuator_trace.rs` writes the trace, `cpp/tests/test_trace.cpp` replays it) and the pressure air model's thrust and gas (`crates/nl-sim/src/pressure_trace_tests.rs`, `cpp/tests/test_pressure_air.cpp`); the other rules are tested against hand-worked values.
- **A third language.** C++, CMake, pybind11 and one more CI job, next to Rust and Python/TypeScript.
- **MuJoCo version.** The car depends on the discrete integrator of the installed MuJoCo 4.2. The implicit integrators computed tyre contacts without the suspension damping, and the parked car bounced forever.

## Where the two differ
These differences are a record, not targets.

Measured on 2026-12-30 on flat ground, realistic mode, from rest, with one-off scripts that are not in the repo:

| | Rapier | MuJoCo |
|---|---|---|
| Rest height of the centre of mass | 0.591 m | 0.594 m |
| Speed after 2 s of full throttle | 28.0 m/s | 22.5 m/s |
| Braking from that speed | 10.7 m/s² | 9.8 m/s² |
| Sliding sideways at 8 m/s | 6.8 m/s² | 7.8 m/s² |
| The same three with `friction_slip = 0.5`: speed | 29.2 m/s | 13.3 m/s |
| braking | 8.3 m/s² | 5.1 m/s² |
| sideways | 5.0 m/s² | 5.0 m/s² |

- **Lengthwise grip.** Rapier halves the forward impulse in its grip check, so a tyre holds twice `friction_slip` when driving and braking. MuJoCo's tyre holds `friction_slip` in every direction. It was not copied: the friction cone has one coefficient per tyre contact here.
- **Rolling over.** Rapier applies a tyre's sideways force close to the height of the centre of mass (`roll_influence` 0.1). The C++ simulator takes the same share of the roll moment back, one step late; without it the car rolled over at full lock from 11 m/s. This copy of Rapier predates the rule above and has yet to be judged against physics.
- **Wheels** have mass and spin in MuJoCo; Rapier's are rays. The springs carry only the chassis, hence the rest height.
- **Body contacts** use MuJoCo's default friction (1), Rapier's average of 0.5 and 1. The underside chamfer is two boxes in the URDF, a hull in Rapier.
- **Wind gusts** come from a different random generator, so a seed gives other gusts. The strength, direction and gust settings are the ones Rust drew.

The pressure air model (`configs/pressure_air.toml`, added 2027-01-01) is MuJoCo's alone: the Rapier runners and the browser game refuse it. The Rust `World` and PD's predictor hold a copy of its thrust and gas rules (`crates/nl-rules/src/pressure_air.rs`, beside `cpp/src/pressure_air.cpp`); the gas' weight and the thinner drag are only in C++. The Rust rules move their centre of mass by the gas for crash speeds, the g-meter and shoves. A world with it cannot be saved as a snapshot.

The gas is a point fixed to the chassis that weighs nothing as compiled. MuJoCo's own `mj_setConst` costs about as much as a step, so it runs twice at each reset (empty and full tank) and the simulator blends the mass constants after every step.

## Training and eval
Added 2026-12-30: a C++ batch steps many cars, and the Rust rules judge them from each car's state (`../TECHNICAL.md` §7.1). Observations, rewards, events and episode rules are not written twice. In training and eval the thruster interlock applies and PD gets the landing view and valve state, as on Rapier.

- **Why hand the state to Rust:** a second copy of the rules in C++ would drift, and a difference in scores could not be blamed on physics.
- **Cost:** every physics step crosses Python twice, and the Rust `World` still holds Rapier for its ground queries. Removing Rapier must replace those.
- **Stage A, seeds 0 to 999, realistic** (`results/mujoco/`): PD 72.9% and the shipped Hybrid 71.9% (with speculative contacts, `../research/hard-hits.md`), against 82.6% and 83.0% on Rapier (`results/widening_2026-11/widened/`). Crashes from hard impacts roughly double (256 against 126 for PD). The extra crashes are real impacts that Rapier's contacts miss (`../EXPERIMENTS.md`, 2026-12-30, "What the Rapier comparison found").
- **Starting drops** are Rapier's: the same pose and velocity. A car that starts moving does so with its wheels not spinning, unless a driver is in it (Stage F): then they start rolling at its speed.
- **Courses** (added 2026-12-31): a course's solid pieces become MuJoCo geoms in that car's world alone, boxes as boxes and ramps and other extruded shapes as one convex hull per segment, and kickers, whose surface twists, as two triangular prisms per segment (`crates/nl-rules/src/course_solids.rs`). Corkscrews, half loops and gaps in the floor are refused by name. A car with such a course gets its own model, compiled when the car is placed. A reset costs 0.71 ms per car on a course with a ramp and a box, against 0.05 ms on Stage F, whose course has no solids, and 0.04 ms on flat ground (`results/mujoco_course_speed.json`, 64 cars, Apple M1 Pro).
- **Course readings:** wheel and body contacts come from MuJoCo and see every solid. Height, terrain probes and the landing view still answer from the Rust `World`; a test compares heights and probes with MuJoCo's rays to 1 mm. Whether the body rests on a car row (Stage C) comes from MuJoCo too: each contact says whether it is on a course solid or the ground.
- **The plate's push** is one change of velocity and spin of the MuJoCo body (Δv = J/m, Δω = I⁻¹L), applied at the start of the physics step after the one that reached the plate.
- **Driving:** the bot's pedal and steer reach the MuJoCo car. The steering knuckles are held by a soft constraint and settle short of the commanded angle under load: measured at 0.91 of it at 2 m/s and 0.68 at 8 m/s with a steer input of 0.05, and 0.88 at 8 m/s with 0.2.
- **Stage F, seeds 1,500,000 to 1,500,999, realistic** (`results/mujoco/`): PD lands 25.0% and the shipped Hybrid 37.6%. Out of bounds is the largest crash cause (228 and 129 runs). In the runs traced, the car landed heading far off the line and the bot's turn back was too wide for the ±40 m bounds. Most other failures are neither: the time limit.

- **Stage D pieces** (added 2026-12-31): a generated course draws only `kicker`, `halfpipe`, `flip_plate` and `kick_plate` (both plates push through the same command). A piece is in only if its hits pass every rule of [hard hits](../research/hard-hits.md#course-pieces) from all 5 starts at every speed from 5 to 35 m/s. Left out, with weight 0 in MuJoCo only: `ramp`, `ramp_gap` (it starts with that ramp), `corkscrew` and `bumps`. A course written by hand may still have ramps and bumps. So Stage D in MuJoCo is not Rapier's Stage D, and their scores do not compare.
- **Stage D, seeds 1,500,000 to 1,500,999, realistic** (`results/mujoco/`): PD succeeds 93.7% and the shipped Hybrid 93.7%: every episode is the same, because no run tilted past 65° and the Hybrid hands the car to the AI only past 120°. The crashes are 52 out of bounds and 11 hard impacts.
- **Stage D's cost** (`results/mujoco_stage_d_speed.json`, Apple M1 Pro, 6 threads): 47,520 car control steps per second with 64 cars and 52,725 with 512, against 113,912 and 152,801 on Stage A. Each reset compiles the car's course: 1.39 ms per car, against 0.04 ms on flat ground. Stage A's speed is as before (112,327 and 152,882).

## Stages C and E, Boost, knocks and wind
Added 2026-12-31. The rules stay in Rust; the C++ car gets what they decide.

- **Hop and Boost** reach the car as part of the throttle command, added to the controller's once. A caller can hold either button per car (`hold_buttons`); the driver bot presses only Hop. `eval --boost` holds Boost for whole episodes, and a recording keeps that in its `boost` metadata. In training nothing holds Boost.
- **A Chaos knock** is one change of velocity and spin of the MuJoCo body (Δv = J/m, Δω = I⁻¹L), applied on the knock's own step.
- **Wind** is set on every placement: the drawn level and direction, and the episode's seed for the gusts. An episode without wind is calm, and calm results are what they were before wind was added. Outside forces (below) can set it instead.
- **Hard hits:** Stage C drives at 5 to 25 m/s, inside the speeds [hard hits](../research/hard-hits.md) trusts for boxes. It never threw the car at a row of parked cars, and it does not cover wind, spin or thrust at the hit. The limits are unchanged.

### All six stages
Seeds 1,500,000 to 1,500,999, plain cars, calm, at commit `30e4561` (`results/mujoco/all_stages/`):

| Stage | PD | Shipped Hybrid | Most crashes (PD, Hybrid) |
|---|---|---|---|
| A, drops | 75.9% | 75.1% | hard impact 234, 239 |
| B, side tip-overs | 100% | 100% | none |
| C, hop (Realistic) | 100% | 100% | none |
| C, hop (Arcade) | 100% | 100% | none |
| D, courses | 93.7% | 93.7% | out of bounds 52, 52 |
| E, knocks | 84.7% | 84.3% | hard impact 98, 100 |
| F, flip plate | 25.0% | 37.6% | out of bounds 228, 129 |

The Hybrid is below PD on A and E, above it on F and the same elsewhere. The policy was trained in Rapier. **Realistic Stage C has no parked cars:** none of its 1,000 episodes draws a row, because the hop it predicts cannot clear one; 475 of 1,000 Arcade episodes do. The draw is a shared rule, the same on Rapier, and was not changed here. So the Realistic row measures a hop on an empty track.

## Outside forces
Added 2026-12-31. `[outside_forces]` in `configs/scenarios.toml` puts wind and sudden shoves on a car on every stage, in training and evals, with one strength from 0 to 1 (`eval --outside-forces`, `--no-wind`, `--no-shoves`; setup presets `wind: half` and `wind: full`). The rules are in `crates/nl-rules/src/outside_forces.rs`. `cpp/` did not change: the wind is a placement's wind and a shove travels in the command row like a Chaos knock. Scores by strength are in [EXPERIMENTS.md](../EXPERIMENTS.md).

- **One scale.** Strength 1 is the `[wind.storm]` wind and shoves up to the `[chaos]` sizes; everything between scales straight. A shove whose size off the centre of mass would exceed the angular limit is shrunk whole, so its point and direction stay what they were.
- **Strength 0 adds nothing.** Stage E's knocks and `--dr`'s wind are as before, and a test compares whole runs with rows saved from the code before the setting.
- **Above 0 this wind replaces `--dr`'s**, so a strength means one wind and `--no-wind` means calm air. **Stage E keeps its knocks at full size**, with the shoves on top: scaling them would have made a low strength an easier Stage E than none.
- **Shoves are aimed at moments, not drawn at a rate.** At most one timed, one in a flip and one just before a touchdown, so that both hard moments are reached on every stage. The config says how each moment is found.
- **Nothing is told to the controller.** Neither the wind nor the shoves are in the observation.
- **Own random streams** (17, wind direction; 18, shoves), with every value drawn whatever the strength and switches, so no older draw moves.
- **MuJoCo only.** The Rapier runners refuse a strength above 0, and the game has no outside forces.

Known limits:
- The touchdown forecast is the Rust `World`'s landing view: a free fall of the centre of mass to the height it rests at on its wheels. With thrusters braking, the real lead is longer. A car coming down on its nose or side can touch before the forecast is short enough, and then gets that shove later or not at all.
- A car that starts tipped past the flip angle, as on Stage B, gets its flip shove on the first step, at rest on its side or near it.
- The forecast is computed on every step a car is in the air until its touchdown shove lands, which costs training and eval speed.

## Not built
Ramps and bumps in Stage D's generated courses, corkscrews, half loops and floor gaps on any course, residual control, Hybrid training and play moments. The single-car `Simulator` still has no interlock, events or observations, and PD flying it (`mujoco_drop`) uses its plain allocation.

## Consequences
- Easier: training at scale can build on the C++ core.
- Harder: physics changes happen twice until Rapier is removed.
- MuJoCo writes its own warnings to `MUJOCO_LOG.TXT` in the working directory. The library leaves that process-wide setting to the program using it.
- Revisit: the first conditions (a C++ engine passes the track tests, or the two engines' scores disagree) were replaced on 2026-12-30 by the direction above.

# ADR-004: A MuJoCo simulator of the car, in C++

**Status:** Accepted
**Date:** 2026-12-30
**Deciders:** Bhavya Modi (owner)
**Amends:** ADR-001 (Rapier is no longer the only physics)

## Direction and rule (2026-12-30)
- **Direction:** MuJoCo will run training, evals and the browser game. Rapier will be removed, last.
- **Not true yet:** the live game still runs Rapier. `simulator` still defaults to `rapier`. MuJoCo training covers only Stages A and B. `models/policy.json` was trained in Rapier.
- **Rule:** MuJoCo is judged against physics, never tuned to match Rapier. Build nothing new on Rapier. Old results stay, marked with the engine that made them.

## Context
The project's goal is now a full simulator of the car, built the way humanoid robots are trained: a URDF, MuJoCo physics, many cars trained at once. It also asked for a check in a second physics engine; the direction above replaces that part. ADR-001 gave the project one Rust core on Rapier, which the game and the shipped policy still use.

## Decision
Build the MuJoCo simulator in C++20 in `cpp/`, on MuJoCo's C API, and use it from Python through a thin pybind11 module (`ninelives_mujoco`). It loads `assets/car/car.urdf`, adds a free joint, ground, thruster actuators and sensors, and applies the game's rules (valve lag, air, drag, wind, tyre grip, bump stop, drive, brake, steering) in the order of `nl-sim`. Every number comes from the existing configs.

- **Why MuJoCo:** it is what robot-learning work trains in. It reads the URDF, has actuators and sensors built in, and models the wheels as real bodies.
- **Why C++:** MuJoCo's native interface is C, so C++ reaches all of it with no binding layer in between, and owns its objects safely with RAII. The core has no Python, threads or file access, so it can be built for the browser.
- **Why Rapier stayed for the game (decided 2026-12-30, replaced the same day by the direction above):** the game, its golden trace and the shipped policy were built on it, it is bit-identical natively and in wasm (ADR-001), and MuJoCo failed 9 of 30 track and drop tests measured on 2026-12-30 (`../plans/cpp-migration.md`).

## Cost
- **Two engines.** The thruster, tank, drag and driving rules now exist twice. A change to one must be made in both. CI compares only the valve lag and air use (`crates/nl-sim/tests/actuator_trace.rs` writes the trace, `cpp/tests/test_trace.cpp` replays it); the other rules are tested against hand-worked values.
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
- **Wind gusts** come from a different random generator, so a seed gives other gusts.

## Training and eval
Added 2026-12-30: a C++ batch steps many cars, and the Rust rules judge them from each car's state (`../TECHNICAL.md` §7.1). Observations, rewards, events and episode rules are not written twice. In training and eval the thruster interlock applies and PD gets the landing view and valve state, as on Rapier.

- **Why hand the state to Rust:** a second copy of the rules in C++ would drift, and a difference in scores could not be blamed on physics.
- **Cost:** every physics step crosses Python twice, and the Rust `World` still holds Rapier for its ground queries. Removing Rapier must replace those.
- **Stage A, seeds 0 to 999, realistic** (`results/mujoco/`): PD 72.9% and the shipped Hybrid 71.9% (with speculative contacts, `../research/hard-hits.md`), against 82.6% and 83.0% on Rapier (`results/widening_2026-11/widened/`). Crashes from hard impacts roughly double (256 against 126 for PD). The extra crashes are real impacts that Rapier's contacts miss (`../EXPERIMENTS.md`, 2026-12-30, "What the Rapier comparison found").
- **Starting drops** are Rapier's: the same pose and velocity. A car that starts moving does so with its wheels not spinning.

## Not built
Hop, Boost, Chaos, courses, wind in the batch, domain randomization, stages C to F, residual control, Hybrid training and play moments. The single-car `Simulator` still has no interlock, events or observations, and PD flying it (`mujoco_drop`) uses its plain allocation.

## Consequences
- Easier: training at scale can build on the C++ core.
- Harder: physics changes happen twice until Rapier is removed.
- MuJoCo writes its own warnings to `MUJOCO_LOG.TXT` in the working directory. The library leaves that process-wide setting to the program using it.
- Revisit: the first conditions (a C++ engine passes the track tests, or the two engines' scores disagree) were replaced on 2026-12-30 by the direction above.

# ADR-006: The rules in a crate without a physics engine

**Status:** Proposed (the owner approves the two direct dependencies below)
**Date:** 2026-12-31
**Deciders:** Bhavya Modi (owner)
**Follows:** [ADR-004](004-mujoco-simulator-in-cpp.md) and [ADR-005](005-browser-game-on-mujoco.md) (Rapier is removed last)

## Context

`nl-sim` held both the game's rules and Rapier, so the controllers and the policy built Rapier too, and PD built a throwaway Rapier world to read the car's mass. Removing Rapier would have meant untangling it from every rule first.

## Decision

- **`crates/nl-rules` holds what needs no engine:** configs, car state, conventions, observation, reward, event rules, thruster cut-off, Hop and Boost, valves and tank, courses, and the types a controller reads. A rule takes plain numbers, never a Rapier body.
- **`nl-sim` holds the Rapier car, world and ground queries,** and everything that flies a `World`: episodes, training, eval runs, play-moment flights, and `control`, which builds what a controller sees.
- **`nl-control` and `nl-policy` depend on `nl-rules` only.** `nl-control`'s tests and examples still fly a world, so they use `nl-sim` as a dev-dependency.
- **`nl-sim` re-exports nothing.** A caller names `nl_rules::…` for a rule and `nl_sim::…` for its `World` side. Where both have a module of one name (`contacts`, `obs`, `thrusters` and others), the `nl-sim` one reads the world and hands plain numbers to the rule.
- **CI checks it:** `scripts/check.sh --step rust-no-rapier` fails if `cargo tree` finds `rapier3d` under `nl-rules`, `nl-control` or `nl-policy`.

No behaviour changes: the golden trace, the snapshot format and the physics fingerprint are as before.

Speed did change: Rapier training, still the default, measured about 3% slower after the split in both pairs of runs. The cause is not known.

### The ground behind a trait

Height, terrain probes, the landing forecast and the landing view ask `nl_rules::ground::Ground` (`distance_down_m`, `surface_below`). `nl-sim/src/ground.rs` answers it from Rapier; ADR-005 step 3 adds the answer for MuJoCo worlds. It is a trait, which [CONTRIBUTING](../../CONTRIBUTING.md) otherwise keeps to what SPEC asks for, because two engines must answer the same questions and the rules must not know which.

### PD's car, without a world

`Pd::for_vehicle` takes mass, inertia and nozzle pushes from the vehicle config. Rapier does not store the configured mass and inertia exactly: it keeps the inverse of the mass and re-diagonalizes the inertia, which changes the last bits, and PD's throttles with them. `nl_rules::chassis_mass` repeats that rounding, and `crates/nl-sim/tests/car_state.rs` compares it bit for bit with a Rapier world. When Rapier goes, delete `chassis_mass` and use the configured values. PD's output then moves by those last bits, so run the fingerprint and evals again.

### Direct dependencies for the owner to approve

Both were already in the build through Rapier, at these versions, so nothing new is downloaded. They are pinned with the features Rapier turns on (`libm`, `scalar-math`), which give the same bits natively and in wasm.

| Crate | Version | Why | Leaves with Rapier |
|---|---|---|---|
| `glam` | 0.33.12 | Rapier's own vector and rotation types, now used by the rules | no |
| `glamx` | 0.3.1 | The eigen solver Rapier uses on the inertia, for `chassis_mass`. The other way was to copy the solver | yes, with `chassis_mass` |

## Rules still in `nl-sim`

None was kept back because moving it changed a result. These stay because they step or hold a `World`, and moving them needs the whole car behind an interface, which is a rewrite:

| File | Rules in it |
|---|---|
| `episode.rs` | when an episode succeeds or ends, settling, touchdown and landing tallies |
| `training.rs` | stage and level choice, per-step reward bookkeeping |
| `stage_start.rs` | how each stage draws and places its start |
| `scenarios.rs` | placing an episode's car (the draws are in `nl-rules`) |
| `world.rs`, `world/external.rs` | the order the rules run in each physics step, knocks, kicks and respawn |

## What still needs Rapier

Steps are those of [ADR-005](005-browser-game-on-mujoco.md#steps). The board cards for them are "Read the ground from MuJoCo" (step 3), "Run all courses and game rules on MuJoCo" (step 4) and "Remove Rapier from the project" (step 12).

| File | What it uses Rapier for | Replaced by |
|---|---|---|
| `Cargo.toml`, `crates/nl-sim/Cargo.toml` | the dependency | step 12 |
| `crates/nl-sim/src/world.rs` | the physics world | step 12: a struct of the car's pose and velocities |
| `crates/nl-sim/src/world/external.rs` | putting another engine's row into the Rapier world | step 12: the only step path, without Rapier |
| `crates/nl-sim/src/ground.rs` | ray casts | step 3 for MuJoCo worlds, step 12 removes this one |
| `crates/nl-sim/src/car.rs` | the raycast vehicle, the chassis body, and the mass read-back behind `World::car_model` (PD's test reference) | step 12: `cpp/` already flies the car |
| `crates/nl-sim/src/course_build.rs` | collider building | step 12: deleted |
| `crates/nl-sim/src/contacts.rs` | reading contacts | step 12: sampled contacts only |
| `crates/nl-sim/src/floor_hook.rs` | a fix for Rapier's floor contacts | step 12: deleted |
| `crates/nl-sim/src/diagnostics.rs` | wheel-ray readouts | step 12: deleted |
| `crates/nl-sim/src/thrusters.rs` | applying nozzle forces | step 12: deleted |
| `crates/nl-sim/src/driver_bot.rs`, `stage_start.rs` | vector and rotation types | step 12: `nl_rules::math` |
| `crates/nl-sim/src/external_tests.rs` | compares with the Rapier path | step 12: deleted |
| `crates/nl-sim/src/pressure_trace_tests.rs` | places the car through a `World` to write the pressure air trace `cpp/` replays | step 12: the trace stays as a fixture |
| `crates/nl-sim/tests/actuator_trace.rs` | writes the trace `cpp/` replays | step 12: the trace stays as a fixture |
| `crates/nl-sim/tests/`: `arena.rs`, `course.rs`, `events.rs`, `playground.rs`, `thruster_signs_in_flight.rs` | vector types, driving a world | steps 4 (`nl-mujoco`) and 12 |

Everything else that flies a world through `nl-sim` (`nl-wasm`, `nl-py`, `nl-moments`, `nl-practice`, the examples and tests) is in ADR-005's "Through calls" table.

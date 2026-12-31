# Moving NineLives to C++

> **Note, 2026-12-30:** the verdict "the game stays on Rust and Rapier" is replaced. See [ADR-004](../adr/004-mujoco-simulator-in-cpp.md). The measurements below stand, including the failures. The comparisons with Rust, and the stage rules that use Rust as the reference, are a record, not a pass mark.

Status: **decided 2026-12-30: the game stays on Rust and Rapier (replaced, see the note above).** Gate 1 passed, gate 2 failed. C++ on MuJoCo
covers the simulator and training only. The stages below were not started.

## Aim

One C++20 simulator on MuJoCo for the browser game, training and evaluation. It replaces the
Rust crates and Rapier. Python stays for training, TypeScript for the page.

## Gate 1: can it run in a browser? Passed 2026-12-30

A simple car (box, four sprung spheres, four thrusters) on MuJoCo 4.2.0, built with Emscripten 7.0.0
and run in Node on the development Mac while it was busy:

| Need | Limit | Measured |
|---|---|---|
| Gzipped wasm | 2.5 MB | 1.24 MB |
| Time per physics step | 1.5 ms per tick | 14.2 us |
| Same state on Mac and web | bit-identical | identical over 2,000 steps |

Both builds used `-ffp-contract=off`. Not covered: the tracks, wheels at speed, a real browser, Linux.

## Gate 2: can MuJoCo drive the tracks?

The game depends on Rapier features that MuJoCo does not have in the same form:

- **Ramps** are single closed triangle meshes with an internal-edge fix. MuJoCo collides a mesh as its
  convex hull. Earlier work found that separate convex segments stopped the car dead at their seams.
- **Fast cars** use continuous collision. At 100 m/s the car moves 0.83 m per step.
- **Wheels** are rays with a tuned suspension and grip model, not bodies.

Test two wheel models: (A) rays cast with `mj_ray`, with the suspension and tyre forces ported from the
Rust model; (B) wheel bodies on suspension joints. Test ramps as convex pieces, height fields and signed
distance fields as needed. Compare with the Rust simulator on the same inputs.

| Test | Pass |
|---|---|
| Rest on flat ground for 10 s | ride height within 1 cm of Rust, no drift |
| 0 to 100 and 0 to 200 km/h, braking, full-lock circle at 20 m/s | within 5% of Rust |
| Drops of 1, 2 and 4 m, level and tilted 20 degrees | same crash or no-crash result, peak suspension travel within 10% |
| Ramp, kicker, halfpipe, bumps at 10, 30, 60 and 100 m/s | no stop at a seam, no tunnelling; take-off speed and angle within 5% |
| One full playground world | step time within budget as wasm; bit-identical on Mac and web |

**Result: failed.** The evidence is in `docs/research/cpp-tracks.md`; the test
program and raw results are on the branch `day/cpp-migration`.

- Rest, flat-ground driving and step time pass.
- 9 of 30 driving tests fail at MuJoCo's default contact settings: three drops, and the ramp, kicker, halfpipe
  and bumps at speed. Three settings derived from Rapier's contact model passed 20, 20 and 19 of 30.
- When the body touches a track at speed, MuJoCo pushes back far harder than Rapier and throws the car.
- One shared maths library makes Mac and web bit-identical, so that failure can be fixed. It does not change the rest.

Not tried: another C++ physics engine, or contact code of our own outside MuJoCo. Either would be a new decision.

If a line fails, record it as it is. A tolerance may only change with a written reason. If the ramps or the
fast car cannot pass, the game stays on Rust and Rapier, and C++ covers simulation and training only. (Replaced 2026-12-30, see the note at the top.)

## Stages after gate 2 (not started)

Each stage is merged only with its tests passing, and the Rust version stays as the reference until stage 6.

1. **Foundation.** CMake for Mac, Linux and web; a pinned MuJoCo; strict warnings; sanitizers; config
   loading; the same random streams as Rust; one set of maths functions, so results match on every platform.
2. **Engine-free rules.** Valve lag, tank, modes, wind, hop and boost, course files and generator, checked
   against values exported from Rust.
3. **World.** Car, wheels, tracks, contacts, crash rules, events, snapshots, a new golden trace.
4. **Control and learning.** Observations, rewards, PD, allocation, policy, stunts, learning from play.
   For the same car state, results must equal Rust's.
5. **Training and scoring.** Python module, batched cars, evaluation. The shipped policy and PD are scored in
   both simulators on the same seeds.
6. **Game.** The web module with the same interface as `nl-wasm`, first behind a setting. It becomes the
   default only when every browser test passes and success rates match or beat Rust's. Then the Rust code goes.

## Costs and risks

- About 22,000 lines of source and 15,000 of tests and examples are ported.
- The shipped policy learned on Rapier. It may need training again, which waits for the owner's approval.
- Until stage 6, two simulators have to agree or explain why they do not.

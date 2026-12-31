# Gate 2: can MuJoCo drive the tracks?

> **Note, 2026-12-30:** the verdict "the game stays on Rapier" is replaced. See [ADR-004](../adr/004-mujoco-simulator-in-cpp.md). The measurements below stand, including the failures. The comparisons with Rust are a record, not a pass mark.

The test program, its Rust reference and the raw results (`cpp/spikes/tracks/`, `crates/nl-sim/examples/gate2_reference.rs`,
`results/cpp_gate2.json`) are on the branch `day/cpp-migration`, not here.

Spike for gate 2 of `docs/plans/cpp-migration.md`, run 2026-12-30. Code: `cpp/spikes/tracks/`. Rust reference: `crates/nl-sim/examples/gate2_reference.rs`. All numbers: `results/cpp_gate2.json`. Rebuild with `MUJOCO_DIR=... sh cpp/spikes/tracks/run.sh <build directory>`, using the MuJoCo 4.2.0 build from gate 1.

The verdict is in the plan: the game stays on Rapier (replaced 2026-12-30, see the note above). Tolerances are the plan's, unchanged. A follow-up the same day tried contact settings taken from Rapier and one maths library for both builds (see the three sections before "Not tested"). The table below is for MuJoCo's default contact settings.

## The plan's table

| Plan line | Rust | C++ | Difference | Result |
|---|---|---|---|---|
| Rest on flat ground for 10 s | 0.593 m ride height, no drift | 0.591 m, no drift | 0.2 cm | **Pass** |
| 0 to 100 and 0 to 200, braking, full-lock circle | 1.983 s, 4.717 s, 35.9 m, 140.4 m, 25.0 m radius | 1.983 s, 4.717 s, 36.1 m, 140.6 m, 25.0 m radius | at most 0.4% | **Pass** |
| Drops of 1, 2 and 4 m | 9 cases | 6 match | one extra crash; travel off by up to 23% | **Fail** (3 of 9) |
| Ramp, kicker, halfpipe, bumps at 10 to 100 m/s | 16 cases | pieces: 10 match; height fields: 9 | no stop and no tunnelling; take-off wrong or lost at 100 (ramp), 30 and 60 (kicker), 60 and 100 (halfpipe), 60 (bumps) | **Fail** |
| One full playground world | 6 to 14 us per tick (native) | 11 to 83 us per tick as wasm, 1.27 MB gzipped; all 5 playground scripts hash the same on Mac and web | within 1.5 ms; but `circle_20` and `kicker_30` do not hash the same with each platform's maths. With one maths library, all 35 scripts do | **Step time: pass. Bit-identical: fail as first built; pass for these scripts with one maths library** |

With convex pieces or height fields the car never stopped at a seam and never tunnelled. Take-off and several crash results are what fail.

## How it was compared

Both simulators ran the same 35 input scripts at 120 Hz with every vehicle number read from `configs/vehicle.toml`. 30 are judged against the table; 5 drive the playground world for timing and hashing. One program, `compare.py`, measures both traces.

Wheel model A was built: Rapier's ray-cast vehicle and the Rust bump stop, on `mj_ray`. Readings chosen for the table's words, which the plan does not define:

- No drift: the car moves less than 1 cm in the last 9 s.
- Stop: horizontal speed on the piece falls below half the speed held.
- Take-off: the last touching tick before the first 0.1 s with no wheel touching.
- Tunnelled: the centre of mass goes below the floor or inside a solid.
- Drop height: the lowest wheel, hanging at rest length, above the floor. "Tilted" was run as both 20 degrees of roll and 20 degrees of nose-down pitch.
- A piece also fails if C++ crashes where Rust drove on.
- Halfpipe: entered at 10 degrees to its axis. Speed was held with a throttle controller.

MuJoCo takes the larger of two friction values where Rapier averages them, so each course shape carries the average of its own friction and the chassis's 0.5, and the car's shapes carry almost none.

## Flat ground

| Measure | Rust | C++ (pieces and hfield, identical) | Difference | Result |
|---|---|---|---|---|
| Ride height after 10 s | 0.593 m | 0.591 m | -0.2 cm | pass |
| Movement in the last 9 s | 0.000 m | 0.000 m | -0.000 m | pass |
| 0 to 100 km/h | 1.983 s | 1.983 s | +0.0% | pass |
| 0 to 200 km/h | 4.717 s | 4.717 s | +0.0% | pass |
| Braking from 100 km/h, distance | 35.93 m | 36.07 m | +0.4% | pass |
| Braking from 100 km/h, time | 2.558 s | 2.558 s | +0.0% | pass |
| Braking from 200 km/h, distance | 140.45 m | 140.61 m | +0.1% | pass |
| Braking from 200 km/h, time | 5.067 s | 5.075 s | +0.2% | pass |
| Full-lock circle, radius | 24.98 m | 24.97 m | -0.1% | pass |
| Full-lock circle, lateral | 1.533 g | 1.534 g | +0.1% | pass |

## Drops

| Drop | Rust crash, travel | C++ crash, travel (pieces and hfield) | Travel difference | Result |
|---|---|---|---|---|
| 1m, level | none, 0.178 m | none, 0.171 m | -4.1% | pass |
| 1m, roll20 | none, 0.162 m | none, 0.163 m | +0.7% | pass |
| 1m, pitch20 | none, 0.179 m | none, 0.189 m | +5.3% | pass |
| 2m, level | none, 0.190 m | none, 0.199 m | +4.8% | pass |
| 2m, roll20 | none, 0.175 m | none, 0.185 m | +6.0% | pass |
| 2m, pitch20 | none, 0.178 m | none, 0.200 m | +12.1% | FAIL |
| 4m, level | hard_impact, 0.184 m | hard_impact, 0.200 m | +8.4% | pass |
| 4m, roll20 | hard_impact, 0.170 m | hard_impact, 0.152 m | -10.8% | FAIL |
| 4m, pitch20 | none, 0.198 m | hard_impact, 0.152 m | -22.9% | FAIL |

The three failures are the same with every track shape, since the drops land on the flat box floor. With 4 sub-steps, the 2 m pitched case passes; the two 4 m cases still fail. The cause is traced under "What still parts them" below.

## Ramp, kicker, halfpipe, bumps

| Piece, m/s | Rust | C++ pieces | Difference (speed, angle) | Result | C++ hfield | Difference | Result |
|---|---|---|---|---|---|---|---|
| ramp, 10 | 9.6 m/s at 6.0 deg, hard_impact | 9.6 m/s at 6.2 deg, hard_impact | -0.0%, +0.2 deg | pass | 9.6 m/s at 6.3 deg, hard_impact | -0.0%, +0.2 deg | pass |
| ramp, 30 | 29.6 m/s at 13.6 deg | 29.6 m/s at 13.7 deg | -0.0%, +0.1 deg | pass | 29.6 m/s at 13.6 deg | +0.0%, +0.0 deg | pass |
| ramp, 60 | 59.4 m/s at 14.2 deg | 59.4 m/s at 14.2 deg | +0.0%, +0.0 deg | pass | 59.4 m/s at 14.2 deg | +0.0%, -0.0 deg | pass |
| ramp, 100 | 97.1 m/s at 13.6 deg | no take-off, hard_impact | take-off lost | FAIL | 80.6 m/s at 26.2 deg | -17.0%, +12.6 deg | FAIL |
| kicker, 10 | no take-off | no take-off | none | pass | no take-off | none | pass |
| kicker, 30 | 28.2 m/s at 1.0 deg | 24.6 m/s at 20.7 deg | -12.6%, +19.7 deg | FAIL | 21.8 m/s at 27.2 deg | -22.6%, +26.2 deg | FAIL |
| kicker, 60 | 58.9 m/s at 2.1 deg, upside_down | no take-off, hard_impact | take-off lost | FAIL | no take-off, hard_impact | take-off lost | FAIL |
| kicker, 100 | no take-off, hard_impact | no take-off, hard_impact | none | pass | no take-off, hard_impact | none | pass |
| halfpipe, 10 | 9.9 m/s at -3.8 deg | 9.9 m/s at -3.9 deg | +0.0%, -0.0 deg | pass | 9.9 m/s at -3.7 deg | -0.0%, +0.1 deg | pass |
| halfpipe, 30 | 29.8 m/s at 5.2 deg | 29.8 m/s at 5.1 deg | +0.0%, -0.0 deg | pass | 29.8 m/s at 5.1 deg | +0.0%, -0.1 deg | pass |
| halfpipe, 60 | 59.4 m/s at 6.3 deg | no take-off, hard_impact | take-off lost | FAIL | no take-off, hard_impact | take-off lost | FAIL |
| halfpipe, 100 | 95.4 m/s at 6.5 deg | no take-off, hard_impact | take-off lost | FAIL | no take-off, hard_impact | take-off lost | FAIL |
| bumps, 10 | no take-off | no take-off | none | pass | no take-off | none | pass |
| bumps, 30 | 29.8 m/s at 4.4 deg | 29.8 m/s at 4.5 deg | +0.0%, +0.0 deg | pass | 29.8 m/s at 4.5 deg | +0.0%, +0.0 deg | pass |
| bumps, 60 | 58.7 m/s at 5.5 deg | no take-off, hard_impact | take-off lost | FAIL | 49.6 m/s at 22.6 deg | -15.5%, +17.0 deg | FAIL |
| bumps, 100 | no take-off, hard_impact | no take-off, hard_impact | none | pass | 82.5 m/s at 22.3 deg | take-off added | FAIL |

What caused the failures:

- On the ramp and halfpipe at speed, the C++ trajectory followed Rust until the chassis touched the track. On the kicker it did not: the wheels part first, because of a fault in how this spike cut the kicker into convex pieces (below).
- In a debugging run of the ramp at 100 m/s (not saved in the results file), one tick with 2.4 cm of body overlap gave about 2.85 MN of normal force and 2.14 MN of friction at a contact point: forward speed fell from 99 to 79 m/s and upward speed rose from 3 to 29 m/s. A soft contact hit that fast either throws the car or reads as a hard impact.
- Removing body friction (a diagnostic, not a candidate, since the Rust body has friction) fixes some cases and breaks others: the score moves by one either way. Friction is part of the cause, not all of it.
- The elliptic cone, finer cells, sub-steps and the swept check did not fix it. Contact settings taken from Rapier did not fix it either (below).

Passing rows can still differ a lot after take-off. At 30 m/s on the bumps the take-off matches, but the car then reaches 8.6 m (Rust 1.4 m) and slows to 16.6 m/s (Rust 27.9). `kicker_100` and `bumps_100` with pieces pass because both simulators crash or neither takes off, with quite different speeds.

## Track shapes and variants

| Variant | Scenarios passed (of 30) | Median us per tick on Mac |
|---|---|---|
| Convex pieces, 1 step per tick | 21 | 2.9 |
| Height fields (0.25 m cells) | 20 | 5.1 |
| Signed distance fields | 12 | 6.5 |
| Pieces, 4 sub-steps | 21 | 6.6 |
| Height fields, 4 sub-steps | 20 | 18.2 |
| Height fields, swept check (4 sub-steps only on ticks that would hit) | 19 | 24.4 |
| Height fields, elliptic friction cone | 20 | 5.1 |
| Height fields, 0.1 m cells | 19 | 9.7 |
| Diagnostic only: pieces, no body friction | 20 | 2.8 |
| Diagnostic only: height fields, no body friction | 21 | 9.2 |

The timings were taken with load averages of 14 to 32, so compare them roughly.

- **Convex pieces** (one hull per loft segment): the simplest, and the best score. No stop or tunnelling at the seams between pieces. **As built here they are wrong on the kicker:** its surface is twisted, Rapier gets two flat triangles per quad, and a convex hull takes whichever diagonal is higher. The pieces stand up to 2 cm above Rust's surface on the first segment and up to 31 cm on the last. Two triangular prisms per quad, split on the same diagonal as Rust, would fix it; that was not run, so the kicker rows for pieces do not measure MuJoCo alone. Height fields sample the true triangles and still fail `kicker_30` and `kicker_60`.
- **Height fields**: no stop or tunnelling. Edges are rounded to the 0.25 m grid, which moves take-off points by up to 0.5 m in the passing cases. The half loop overhangs, so it stays in pieces.
- **Signed distance fields**: far worse. It fails 15 of the 16 ramp, kicker, halfpipe and bump cases, and the car stopped on the bumps at 10 and 100 m/s.

Fast cars were also driven into a 0.3 m wall (the halfpipe wall's thickness) at 10, 30, 60 and 100 m/s. Nothing got through in any variant, but at 100 m/s the overlap reached 0.51 to 0.66 m, more than the wall is thick, so this is a thin margin and not proof against tunnelling. More sub-steps did not reduce it. Cost per tick in that probe: 1 step 2.3 us, 2 steps 3.5 us, 4 steps 6 us, 8 steps 11 us, swept check 3.3 to 4.3 us, 0.1 m margin about 2 to 2.4 us. The margin was tried only in this probe.

## Playground, size and determinism

| Script | Rust end | C++ pieces end | C++ hfield end | Web us per tick, pieces / hfield | Mac and web hash |
|---|---|---|---|---|---|
| boulevard | hard_impact, tick 580 | hard_impact, tick 569 | hard_impact, tick 569 | 37 / 33 | same |
| halfpipes | hard_impact, tick 575 | hard_impact, tick 90 | hard_impact, tick 89 | 42 / 13 | same |
| half loop | stuck, tick 516 | hard_impact, tick 233 | hard_impact, tick 233 | 42 / 13 | same |
| bump strip | no crash, tick 1200 | no crash, tick 1200 | no crash, tick 1200 | 42 / 11 | same |
| weave | hard_impact, tick 260 | hard_impact, tick 259 | hard_impact, tick 259 | 42 / 12 | same |

Weave ends 1 tick from Rust, boulevard 11 ticks, and bump strip the same, each with the same result. Halfpipes and half loop do not: C++ reports a hard impact at tick 90 and 233, where Rust runs to 575 and ends stuck at 516. These scripts are not judged by the plan's table.

Building the world takes 75 to 83 ms as wasm with pieces (663 geoms) and about 238 ms with height fields (146 geoms).

`sin`, `cos`, `tan`, `asin`, `acos`, `atan2`, `exp`, `log` and `pow` each gave different bits on Mac and web; only `sqrt` matched. So the matching playground hashes do not show that the build is bit-identical. `circle_20` diverges at tick 556 (positions 1e-9 m apart by the end) and `kicker_30` with pieces differs in the state hash below the printed precision. One set of maths functions, which the plan's stage 1 already lists, fixes it (below).

## Contact settings taken from Rapier

The first runs left `solref` and `solimp` at MuJoCo's defaults. These three settings were derived, listed, and only then run, each on all 30 judged scenarios with convex pieces.

What Rapier 0.36.1 does with a car touching a fixed shape, as this project runs it (the sim changes only the step length and turns continuous collision on for the chassis): 4 solver sub-steps of 1/480 s; a soft constraint of 60 Hz and damping ratio 10, which removes overlap at 18.14 per second and applies 0.942 of a rigid contact's impulse; contacts found 2 cm before the surfaces meet; push-out speed capped at 3 m/s. The numbers are read from Rapier by `gate2_reference.rs`.

| Rapier | MuJoCo | Note |
|---|---|---|
| Share of rigid impulse, 0.942 | `solimp` = (0.942, 0.942, ...) | Same meaning for one contact. With the pyramidal cone the normal direction is not exactly this |
| Approach stopped within one sub-step | `solref` time constant = 2 timesteps | Rapier is far stiffer (0.27 ms); this is MuJoCo's limit (`refsafe`) |
| Overlap removed at 18.14 per second | `solref` damping ratio 1.40 (at 1/120 s), 2.62 (at 1/480 s) | Chosen so the slow root of the spring matches |
| Contacts 2 cm early | `margin` = 0.02 on the course, `gap` as before | Not the same thing: MuJoCo then holds the car 2 cm off the surface. "Touching" is measured from there |
| Push-out cap, 3 m/s | none | Reached only at 16 cm overlap |
| Speculative contact and continuous collision (the car is stopped short of the surface) | none used | 4.2 has a `speculative` flag and a `discrete` integrator; neither is a `solref`, `solimp`, `margin` or `gap` setting, and neither was tried |
| Gravity integrated in 4 sub-steps | only with 4 MuJoCo sub-steps | See the drop trace |
| Friction solved without softness, from the normal impulse | none | MuJoCo solves normal and friction together |

MuJoCo's defaults were already close to the direct mapping: they stop an approach at 100 per second against its 120.

| Setting | What and why | Passed (of 30) | Failing |
|---|---|---|---|
| MuJoCo defaults, for reference | the baseline | 21 | `drop_2m_pitch20`, `drop_4m_roll20`, `drop_4m_pitch20`, `ramp_100`, `kicker_30`, `kicker_60`, `halfpipe_60`, `halfpipe_100`, `bumps_60` |
| (a) direct mapping | Rapier's values through MuJoCo's contact model: the plain question | 20 | `drop_2m_pitch20`, `drop_4m_roll20`, `drop_4m_pitch20`, `ramp_100`, `kicker_30`, `kicker_60`, `halfpipe_60`, `halfpipe_100`, `bumps_30`, `bumps_60` |
| (b) contacts before overlap | (a) and a 2 cm margin, because Rapier finds contacts that early | 20 | `drop_4m_roll20`, `drop_4m_pitch20`, `ramp_60`, `ramp_100`, `kicker_10`, `kicker_30`, `kicker_60`, `halfpipe_60`, `halfpipe_100`, `bumps_60` |
| (c) with 4 sub-steps | (b), because Rapier solves in 4 sub-steps, which also allows a shorter time constant | 19 | `drop_4m_roll20`, `drop_4m_pitch20`, `ramp_60`, `ramp_100`, `kicker_10`, `kicker_30`, `kicker_60`, `halfpipe_60`, `halfpipe_100`, `bumps_30`, `bumps_60` |

The score goes from 21 to 20, 20 and 19. No setting fixed a ramp, kicker or halfpipe case that failed before. The margin costs cases that passed (`ramp_60`, `kicker_10`, which stops on the piece); those were not traced.

## What still parts them

(a) and (b) tie for best at 20. (a) was traced, because (b) newly fails at ordinary speeds (a stop on the kicker at 10 m/s, the ramp at 60).

- `ramp_100`: the two match until the chassis meets the ramp. C++ closes on it at 0.4 m/s and leaves at 32 m/s (6.9 MN normal, 5.1 MN friction); Rust gains 2 m/s upward.
- `halfpipe_60`: the same at the wall. C++ closes at 2.3 m/s and leaves at 8.6 m/s (2.3 MN); Rust changes by 0.5 m/s.
- `kicker_30`: the wheels part first, at tick 126, on pieces that stand above Rust's surface (the fault above). Under (a) it later crashes on landing, at tick 214.
- `drop_4m_pitch20`: not softness. With 1 step per tick MuJoCo falls 3 cm further than Rapier, which integrates gravity in 4 sub-steps, so the nose reaches the floor. With 4 sub-steps the heights agree until the impact tick, where Rust's car moves 1 cm less than its velocity would carry it (most likely its continuous collision) and C++'s hits.

Both rigid-contact cases point at one thing: when the car slides fast, MuJoCo's friction and normal forces are solved together and the normal force grows far beyond what stopping the approach needs. This is a reading of the forces; the elliptic cone, run with default settings on height fields, gave nearly the same `ramp_100` numbers, so it is not the pyramid alone.

## One maths library

The spike was built a second time with musl's maths, from the sources Emscripten ships, linked into both builds ahead of the platform's own, including MuJoCo's calls. All 35 scripts then hash the same on Mac and web with convex pieces, `circle_20` and `kicker_30` included, and all ten maths hashes match. The pass list is the same as before.

What it took, in `run.sh`: compile about 45 musl files for each target; on Mac, two small stand-in headers, `-U__FP_FAST_FMA` (musl otherwise takes a fused multiply-add path that wasm does not have), a stub for Apple's combined sin-and-cos call, and linking MuJoCo from the object files of its gate 1 build, since calls inside its dylib cannot be redirected. Height fields were not run this way. Linux and browsers were not run.

## Not tested

- Wheel model B (wheel bodies on joints). It was not built. Model A already matches Rust on flat ground, and the failures start at body contact, which B would not change.
- A real browser, Linux, or a quiet machine. The web build ran in Node.
- The half loop, corkscrew, car rows, walls and kick plates as judged tests.
- Thrusters and boost.
- MuJoCo's `speculative` flag and `discrete` integrator, or a custom body contact written outside MuJoCo's solver.
- Convex pieces split on Rust's diagonal.
- Whether the Rust build itself is bit-identical between Mac and web.

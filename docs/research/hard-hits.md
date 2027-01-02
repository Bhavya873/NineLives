# Hard hits on obstacles

Does the MuJoCo car bounce off a ramp or wall like a real one, or get flung into the sky? Mostly it bounces, now that MuJoCo's speculative contacts are on. Before, a fast car sank up to 1.14 m into a wall and could go through it. Some hits still cannot be trusted: the tables under [what can be trusted](#what-can-be-trusted), [course pieces](#course-pieces) and [obstacle top speeds](#obstacle-top-speeds) say which.

```
cmake --build build/cpp -j && build/cpp/hard_hits .     # rewrites results/hard_hits.json
```

MuJoCo 4.2.0. Two runs of the command gave byte-identical files.

## Pass rules

The hits and rules are in `cpp/hard_hits/hits.{hpp,cpp}`. Commit `765f506` set them, before any hit was run.

The car flies at an obstacle with no air, no throttle and no pedal, so only gravity and contacts push it. Each hit is watched for 0.5 s after the first touch. A hit passes only if all of these hold, for every start position tried:

| Rule | Limit | Why |
|---|---|---|
| No energy gained | Motion, gravity and spring energy, less the tyre roll correction's work, never above the start by more than 6 J plus 0.1% of the arriving kinetic energy | Contacts, dampers and friction only take energy. Stored contact energy is not counted, which only lowers the sum. 6 J is one tick of free fall (½·m·g²·dt²); a gain of 0.1% changes a speed by under 0.05% |
| Not thrown back | The centre of mass leaves along a surface normal no faster than it arrived along it, plus g·dt (0.08 m/s) | An impact cannot return more speed than it took |
| Not flung up | Upward speed stays within the same limit | A wall's normal is level, so the rule above says nothing about the sky |
| Nothing passes through | No box or tyre centre goes into or through an obstacle or below the ground; no part gets past a wall's far face | |
| MuJoCo keeps running | No MuJoCo warning | |

**Arrival speed** is the car's speed into the surface, taken along the normal where it first touches, found from the shapes alone before the run (so a lip or an edge has one too). On the curved ramp and the kicker the car can climb on to steeper parts, so their slopes count as well and the steepest sets the limit.

**Limits of the rules.** The speed rules are exact for one frictionless touch. With friction, an off-centre hit can turn forward speed into lift by more than these rules allow, and a second touch can follow the first. No rigid-body hand calculation was made for those cases, so a hit that breaks a rule is treated as untrusted, not as proven wrong.

**Also recorded, with no limit:** the largest push of the obstacles in one MuJoCo step, the largest push of everything but gravity averaged over a tick (from the momentum change, so step sizes compare), and the deepest overlap.

**Changed after the first run.** The rules and the list of hits did not change. Two faults in the measurement and the shapes did, and every number here comes from after both:
- The arrival speed read 0 for some face-on hits: the search for the first touch landed exactly on the surface, where the normal is rounding noise. It now stops 50 µm short.
- The kicker's quads were split on the higher diagonal, which is the surface one convex hull would give. They are now split as the game's mesh is, on the lower one.

The speeds in between and the combined fixes were added after the first results.

## Hits

Each at 10, 30, 60 and 100 m/s, each from 5 start positions spread over one tick's travel (0.83 m at 100 m/s). The worst of the 5 is reported.

| Obstacle | Shape | Attitudes |
|---|---|---|
| `face_15`, `face_30` | Flat slope, 15° over 8 m and 30° over 6 m | level, nose down 10°, rolled 10° |
| `ramp_18` | The game's curved ramp, 12 m to 18° | as above |
| `kicker` | Twisted surface, 10 m, 3 m wide, to 20°; two triangular prisms for each segment | straddling, fully on, straddling rolled 10° |
| `wall_0.3`, `wall_1.0` | Walls 6 m high, 0.3 and 1.0 m thick | square, yawed 30°, nose down 20°, rolled 20° |
| `edge` | A wall's end, met by 0.4 m of the car's right side | level, yawed ±15°, rolled 20° |
| `lip` | A table top 2 m high, met in the air with the lower body 0.2 m below it | level, nose up 15°, nose down 15° |

The car skims the ground, 2 cm clear, at the slopes, walls and edge.

## What was tried

108 hits each. A hit can break more than one rule. "Before" is what shipped: no speculative contacts, one MuJoCo step per tick, default `solref` and `solimp`.

| Run | Change | Passed | Passed through | Thrown back | Flung up | Energy gained | Deepest overlap (m) | Hardest tick (MN) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `before` | | 67 | 29 | 3 | 12 | 0 | 1.14 | 12.6 |
| `body_stiff` | body solref 0.004 1 | 65 | 14 | 19 | 27 | 0 | 0.74 | 20.7 |
| `tyre_stiff` | tyre solref 0.004 1 | 68 | 25 | 4 | 15 | 0 | 1.12 | 18.2 |
| `body_soft` | body solref 0.05 1 | 65 | 36 | 0 | 7 | 0 | 1.70 | 10.8 |
| `tyre_soft` | tyre solref 0.05 1 | 67 | 30 | 2 | 12 | 0 | 1.14 | 12.6 |
| `body_overdamped` | body solref 0.02 3 | 63 | 33 | 3 | 12 | 0 | 1.49 | 10.5 |
| `tyre_overdamped` | tyre solref 0.02 3 | 69 | 29 | 2 | 10 | 0 | 1.13 | 12.6 |
| `body_hard` | body solimp 0.99 0.999 0.001 | 69 | 27 | 3 | 12 | 1 | 1.14 | 20.7 |
| `tyre_hard` | tyre solimp 0.99 0.999 0.001 | 66 | 29 | 4 | 12 | 0 | 1.20 | 12.6 |
| `body_progressive` | body solimp 0.1 0.95 0.2 | 71 | 29 | 0 | 8 | 0 | 1.14 | 12.6 |
| `tyre_progressive` | tyre solimp 0.1 0.95 0.2 | 68 | 28 | 3 | 12 | 0 | 1.14 | 12.6 |
| `body_slippery` | body friction 0.3 | 64 | 29 | 3 | 13 | 0 | 1.14 | 12.6 |
| `steps_2` | 2 steps per tick | 81 | 18 | 0 | 9 | 0 | 0.93 | 13.1 |
| `steps_4` | 4 steps per tick | 86 | 17 | 0 | 5 | 0 | 0.84 | 13.4 |
| `steps_8` | 8 steps per tick | 88 | 14 | 0 | 6 | 0 | 0.78 | 13.3 |
| `margin_5cm` | obstacles push from 5 cm away | 69 | 26 | 3 | 13 | 0 | 1.13 | 12.7 |
| `margin_20cm` | obstacles push from 20 cm away | 77 | 16 | 5 | 14 | 0 | 0.96 | 12.7 |
| **`speculative`** | **`mjENBL_SPECULATIVE`** | **100** | **0** | **3** | **6** | **0** | **0.42** | **21.1** |
| `other_shapes` | boxes for slopes, convex pieces for walls and tables | 67 | 29 | 2 | 12 | 0 | 1.14 | 12.6 |
| `speculative_steps_2` | speculative, 2 steps | 100 | 2 | 3 | 5 | 0 | 0.66 | 21.5 |
| `speculative_steps_4` | speculative, 4 steps | 90 | 14 | 1 | 3 | 0 | 0.80 | 23.6 |
| `speculative_progressive` | speculative, body solimp 0.1 0.95 0.2 | 102 | 0 | 2 | 5 | 0 | 0.42 | 20.2 |
| `speculative_margin_5cm` | speculative, 5 cm margin | 104 | 0 | 0 | 4 | 0 | 0.32 | 19.8 |
| `steps_4_progressive` | 4 steps, body solimp 0.1 0.95 0.2 | 88 | 18 | 0 | 2 | 0 | 0.84 | 13.4 |

- **Speculative contacts** are the only change that stops everything passing through.
- **Smaller steps help without it and hurt with it.** MuJoCo speculates only for a geom that moves further in a step than it is thin. With smaller steps fewer geoms do, and the ordinary soft contact takes over. So no stepping that switches near contact was built.
- **No contact setting helped much on its own.** A stiffer body passes through less and throws the car more; a softer one does the reverse. The box and convex-piece forms of each shape did about the same.
- **Energy was not the problem.** Only one run gained any, in one hit. A car flung upward had usually lost energy, which is why the speed rules are needed.

## What was chosen

**Speculative contacts on, everything else as before** (`cpp/include/ninelives/scene.hpp`).

| Obstacle | Before | Chosen | Deepest overlap (m), before and chosen |
|---|---:|---:|---|
| `face_15` | 3 of 12 | 7 of 12 | 0.26, 0.15 |
| `face_30` | 9 of 12 | 12 of 12 | 0.51, 0.16 |
| `ramp_18` | 9 of 12 | 11 of 12 | 0.19, 0.10 |
| `kicker` | 12 of 12 | **10 of 12** | 0.14, 0.08 |
| `wall_0.3` | 4 of 16 | 16 of 16 | 1.14, 0.21 |
| `wall_1.0` | 12 of 16 | 16 of 16 | 1.12, 0.42 |
| `edge` | 11 of 16 | 16 of 16 | 0.89, 0.37 |
| `lip` | 7 of 12 | 12 of 12 | 0.75, 0.32 |

What it costs:
- **The kicker is a little worse.** Two hits at 100 m/s now leave its surface slightly faster than the rule allows.
- **Hits are harder.** The car stops at the surface in about one tick instead of sinking in over several: up to 21 MN against 12.6 MN, both averaged over a tick. The single-step obstacle pushes of up to 158 MN in `before` (`peak_force_n`) are a car jammed between a wall and the ground: the two push against each other and nearly cancel, so the car as a whole feels far less. A real car would crush over a longer time, which nothing here models.
- **Time.** One physics tick of a tumbling drop took 8.2 µs against 7.0 µs (three repeats of 1,000 drops on an M1 Pro, load average 4 to 7; a one-off program not in the repo, so no result file backs it). Batch training speed was not measured again.

Two better counts were not taken:
- **5 cm margin** (4 more hits): every solid then holds the car 5.0 cm above itself, measured on a resting car (0.644 m against 0.594 m), and the ground does not.
- **Progressive body contact** (2 more hits): it changes flat-ground contacts too, and PD on Stage A fell to 71.8% from 72.9% (a one-off run; its report was not kept).

### Wheels, crash rules and flat ground

- A wheel on any fixed solid now counts as touching, as one on the ground does.
- The tyre roll correction uses only friction along the surface touched. A wall's push along the axle is not grip.
- A speculative contact pushes while the surfaces are still apart. Left alone, the crash rules would read the arrival speed a tick late: a roof hit at 8.8 m/s read 5.6 m/s, under the 6 m/s crash speed. A contact that pushes is now reported as touching, to the crash rules and in recordings alike. MuJoCo's distance for a contact found before the surfaces meet is not the gap, so a recording's distance is not one either for that step.
- A fast wheel reports contact from the step that brings it down, while still apart at that step's start: a car dropping at 30 m/s reported it with its tyres 6 cm up. Air refill, the drive and the controller's input see it that step.
- PD on Stage A, seeds 0 to 999, realistic: **72.8% before, 72.9% after** (hard impacts 261 and 256). The shipped Hybrid: 72.0% and 71.9%. Command: `python -m ninelives.eval --simulator mujoco --controller pd --stage A`; reports in `results/mujoco/`.

## What can be trusted

Chosen settings, run at 5, 10, 15, 18, 20, 25, 30, 35, 36, 38, 40, 45, 50, 60, 70, 80, 90 and 100 m/s (363 of the 378 hits at the speeds in between pass). "Trusted" means all 5 start positions passed at each speed listed. Nothing is claimed between those speeds or for other attitudes.

| Obstacle | Attitude | Trusted speeds (m/s) | Failed |
|---|---|---|---|
| `face_15` | level | all but 38 and 100 | flung up |
| | nose down 10° | all, 5 to 100 | |
| | rolled 10° | **5, 15 and 20 only** | flung up at the other 15 |
| `face_30` | level, nose down 10°, rolled 10° | all, 5 to 100 | |
| `ramp_18` | level | all, 5 to 100 | |
| | nose down 10° | all but 80 | thrown back and flung up |
| | rolled 10° | 5 to 90 | thrown back and flung up at 100 |
| `kicker` | straddling | all but 70 | thrown back |
| | fully on | 5 to 80 | thrown back at 90 and 100 |
| | straddling, rolled 10° | 5 to 90 | thrown back at 100 |
| `wall_0.3`, `wall_1.0` | square, yawed 30°, nose down 20°, rolled 20° | all, 5 to 100 | |
| `edge` | level, yawed ±15°, rolled 20° | all, 5 to 100 | |
| `lip` | level, nose up 15°, nose down 15° | all, 5 to 100 | |

## Course pieces

Which pieces of `configs/pieces.json` may Stage D draw in MuJoCo? Each was built at the hardest end of its ranges and thrown at with the shipped settings, at 5, 10, 15, 18, 20, 25, 30 and 35 m/s (Stage D's driver aims for at most 30). The rule, set before the first run (`cpp/hard_hits/hits.hpp`): a piece is in only if all 5 start positions pass at every speed and attitude. Every hit is in `results/hard_hits.json` under `course_pieces`.

| Piece | Shape thrown at | Attitudes | Passed | In Stage D |
|---|---|---|---:|---|
| `kicker` | 3.5 m wide, to 8°, 15 m long | as `kicker` | 24 of 24 | yes |
| `halfpipe` | Right wall, radius 5 m, 25 m long | as `kicker` | 24 of 24 | yes |
| `ramp` | 15 m long to 8° | as the slopes | 21 of 24 | **no** |
| `ramp_gap` | The pit's exit slope (18°), from the pit floor | as the slopes | 24 of 24 | **no**: it starts with the ramp above |
| `corkscrew` | 3.5 m wide, to 8° with 10° of bank | as `kicker` | 21 of 24 | **no** |
| `bumps` | Five, 0.4 m high and 10 m long | as the slopes | 6 of 24 | **no** |
| `flip_plate`, `kick_plate` | No solids | | | yes |

The hits that ruled a piece out. Every failure broke "not thrown back", "not flung up" or both; none passed through or gained energy. The limit is the arrival speed plus 0.08 m/s; the worst of the 5 starts is shown.

| Piece | Attitude, speed (m/s) | Limit (m/s) | Thrown back (m/s) | Flung up (m/s) |
|---|---|---:|---:|---:|
| `ramp` | nose down 10°, 30 | 4.3 | 6.5 | 7.0 |
| `ramp` | nose down 10°, 35 | 5.0 | 8.4 | 8.8 |
| `ramp` | rolled 10°, 35 | 5.0 | 6.6 | 7.1 |
| `corkscrew` | fully on, 25 | 5.3 | 5.5 | 5.6 |
| `corkscrew` | fully on, 30 | 6.3 | 7.0 | 7.1 |
| `corkscrew` | fully on, 35 | 7.3 | 7.6 | 7.7 |
| `bumps` | level, 15 | 1.3 | passes | 1.4 |
| `bumps` | nose down 10°, 20 | 1.7 | passes | 2.6 |
| `bumps` | rolled 10°, 25 | 2.1 | 5.2 | 6.5 |
| `bumps` | rolled 10°, 35 | 2.9 | 6.0 | 8.0 |

**The bumps' rebound** is measured along their up faces only. The first run also used the down face, which leans forward, so the car's forward speed counted as rebound and all 24 hits failed. The measurement was corrected after that run; the pass rules did not change.

**What the halfpipe hits reach.** The car flies along the wall, so it meets the wall's end: fully on, the flat end face; straddling, the foot of the curve. A fast sideways hit on the curved surface is not measured.

**These rules are strict on gentle shapes.** The arrival speed into a shallow surface is small, so the allowance is small, and a car on springs can bounce by more than that without anything being wrong: level over the bumps at 15 m/s it leaves upward at 1.4 m/s against a limit of 1.3. The bumps' largest miss, 8.0 against 2.9, is not that small. As above, a failed hit is untrusted, not proven wrong. No measurement here tells a suspension's bounce from a fault in the contacts, so the pieces stay out. The 18° `ramp_18` in the table above has a larger allowance, because the car arrives into a steeper surface.

## Obstacle top speeds

How fast may a scenario of each obstacle in `configs/obstacles.toml` go? Both cars are thrown at the scenario generator's own shapes under the shipped settings and the [pass rules](#pass-rules) above.

```
cargo run --release -p nl-rules --example obstacle_throws -- build/obstacle_throws.toml
cmake --build build/cpp -j
build/cpp/hard_hits . --shapes build/obstacle_throws.toml --car current    # results/obstacle_hits_current.json
build/cpp/hard_hits . --shapes build/obstacle_throws.toml --car reported   # results/obstacle_hits_reported.json
```

This method was committed before the first of these hits was run.

- **Shapes.** Each variation is drawn by the generator with no condition, at 5 m/s so that no gap is lengthened, with gaps at their short end and the sizes, turn and offset of one piece (or of pieces side by side) at an end of their ranges, in every combination: 330 shapes. Each is cut out of its course and moved so that the car arrives along +X, as the driver's line does, so a turned, zigzag or shifted piece is met at its angle. Sideways, 0 is the piece's centre line, or the foot of the halfpipe wall thrown at.
- **Attitudes.** Ramps and table tops: as the slopes above. Kickers and halfpipe walls: as the kicker above, mirrored for one on the left.
- **Speeds.** Those of the course pieces: 5, 10, 15, 18, 20, 25, 30 and 35 m/s, each from 5 starts, watched for 0.5 s after the first touch. A table top's hit is watched for longer by the time to reach the start of its last climb, so the second rise of `two_levels` is met.
- **Cars.** Current and reported, in still, empty air. The energy rule takes the springs from the car's `vehicle.toml` and the one-tick allowance from its mass.
- **Faces.** The speed rules are measured along the faces the car can climb on to. A face leaning along +X is left out, as for the bumps (the way down a table top, and a halfpipe wall the car is moving away from); each result counts them. Of a halfpipe, only the wall thrown at counts.
- **Top speed.** A variation's is the last tested speed below the first one at which any start of any shape and attitude fails, the lower of the two cars. An obstacle's is the lowest of its variations that have one. A variation that fails at 5 m/s on either car is switched off.
- **Plates and slippery patches** have no solids, so they have no hit. The results list them without a top speed. The ramp after a patch is thrown at on the car's own grip.

**Changed after the first run.** Both cars' runs stopped at the third kicker variation: the search for the first touch gave up after 1,000 steps. A kicker's triangles take turns rising along the car's path and lying level with it, and each step moves only by the clearance left, so a car gliding 1 mm over a level one needs thousands. The limit is now 100,000. A search that had already found its touch is unchanged, and the shapes, attitudes, speeds and rules are as above. The halfpipe results had been seen by then.

### Results

The lower car's speed of each obstacle's lowest variation:

| Obstacle | Top speed (m/s) | Before, provisional |
|---|---:|---:|
| `halfpipe` | 35 | 35 |
| `kicker` | 25 | 35 |
| `table_top` | 20 | 25 |
| `ramp` | 18 | 25 |
| `slippery_patch` | 18, from its ramp | none |
| `flip_plate`, `kick_plate` | 28, not measured | 28 |
| `split_grip_road` | 28, not measured | none |

No variation failed at 5 m/s, so none is switched off. The 28 m/s of the plates and the split-grip road is the top of `scenarios.toml`'s `stage_f.speed_m_s`, not a hit result.

Each variation and car, with the first speed that failed and the worst hit there (speeds in m/s; "back" and "up" are the rebound and lift over the limit, the arrival speed plus 0.08):

| Obstacle | Variation | Car | Top speed | First failure | Attitudes that failed there | Worst hit |
|---|---|---|---:|---:|---|---|
| `halfpipe` | `centred` | current | 35 | none | | |
| `halfpipe` | `centred` | reported | 35 | none | | |
| `halfpipe` | `off_centre` | current | 35 | none | | |
| `halfpipe` | `off_centre` | reported | 35 | none | | |
| `halfpipe` | `two_shifted` | current | 35 | none | | |
| `halfpipe` | `two_shifted` | reported | 35 | none | | |
| `kicker` | `one_side` | current | 25 | 30 | straddling rolled 10° | back 6.3, up 5.9 (limit 4.0) |
| `kicker` | `one_side` | reported | 30 | 35 | fully on, straddling rolled 10° | back 7.7, up 7.0 (limit 4.7) |
| `kicker` | `pair` | current | 25 | 30 | straddling rolled 10° | back 6.2, up 5.8 (limit 4.0) |
| `kicker` | `pair` | reported | 25 | 30 | straddling rolled 10° | back 5.1, up 4.6 (limit 4.0) |
| `kicker` | `zigzag` | current | 25 | 30 | fully on, straddling rolled 10° | back 7.0, up 6.3 (limit 4.2) |
| `kicker` | `zigzag` | reported | 25 | 30 | straddling rolled 10° | back 5.9, up 5.7 (limit 4.6) |
| `ramp` | `straight` | current | 18 | 20 | nose down 10° | up 2.4 (limit 2.2) |
| `ramp` | `straight` | reported | 18 | 20 | nose down 10° | back 2.3, up 2.6 (limit 2.2) |
| `ramp` | `turned` | current | 18 | 20 | nose down 10° | up 2.4 (limit 2.2) |
| `ramp` | `turned` | reported | 18 | 20 | nose down 10° | up 2.3 (limit 2.2) |
| `ramp` | `two` | current | 18 | 20 | nose down 10° | up 2.4 (limit 2.2) |
| `ramp` | `two` | reported | 18 | 20 | nose down 10° | back 2.3, up 2.6 (limit 2.2) |
| `slippery_patch` | `before_ramp` | current | 18 | 20 | nose down 10° | up 2.4 (limit 2.2) |
| `slippery_patch` | `before_ramp` | reported | 18 | 20 | nose down 10° | back 2.3, up 2.6 (limit 2.2) |
| `table_top` | `flat` | current | 20 | 25 | nose down 10° | back 4.3, up 4.3 (limit 3.1) |
| `table_top` | `flat` | reported | 20 | 25 | nose down 10° | back 3.7, up 3.7 (limit 3.4) |
| `table_top` | `sloped` | current | 20 | 25 | nose down 10° | back 3.9, up 4.3 (limit 3.1) |
| `table_top` | `sloped` | reported | 20 | 25 | nose down 10° | back 3.7, up 3.7 (limit 3.4) |
| `table_top` | `two_levels` | current | 20 | 25 | level, nose down 10° | back 5.4, up 5.4 (limit 3.1) |
| `table_top` | `two_levels` | reported | 20 | 25 | level, nose down 10° | back 3.6, up 3.6 (limit 3.1) |

Of 7,920 hits for each car, 7,530 (current) and 7,595 (reported) pass. None passed through, gained energy or stopped MuJoCo; every failure is "not thrown back", "not flung up" or both. The halfpipe and one-side kicker hits, also run on a single thread, came out the same as on eight.

### How far to trust these

- **The kicker's 25 m/s rests on rare bounces.** At 30 m/s only one or two starts in five fail, and in one such hit (current car, 8°, 3.5 m wide, rolled 10°) moving the shape up by 0.01 mm turned a rebound of 6.3 m/s into 1.2 (a one-off probe, not in the repo). The hand-built course kicker above is the same shape and passes 30 and 35. A failed hit is untrusted, so the rule stands; equally, a pass means these shapes and starts passed, not every one near them.
- **The ramp fails gently and at its shallow end.** The failing hits at 20 m/s are all nose down 10° on to the 6° ramp, which the car arrives into more slowly than the 8° one, so the allowance is smaller.

### What these hits do not cover

- Sizes, turns and offsets between the ends of their ranges, and longer gaps.
- A car that arrives spinning, thrusting or in wind.
- The take-off conditions, whose shorter run-up makes the line reach a zigzag's first kicker at a sharper angle than any tried.
- Each piece is thrown at on its own, from level flight at ground height: a landing from one piece on to the next is not tried, nor what follows the watch time.
- The halfpipe hits meet the walls' ends and feet, as above.
- Plates, and the landing after them.
- A ramp met with a tyre still on a slippery patch.

## Not covered

By the first two lists of hits (the obstacle top speeds have [their own](#what-these-hits-do-not-cover)):

- A car that arrives spinning, thrusting, or in wind.
- Two obstacles at once, and moving obstacles.
- Obstacles in the game or in recordings: a recording cannot describe a convex piece. MuJoCo training takes course solids (ADR-004), and its contacts see them, but the drives and drops tested there are not this table's hits.
- A wheel touching the side of a solid counts as a wheel on the ground does, for air refill and the thruster interlock.
- MuJoCo speculates from each step's starting velocity, so something accelerated through a surface within one step is not caught.

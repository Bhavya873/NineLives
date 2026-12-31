# Hard hits on obstacles

Does the MuJoCo car bounce off a ramp or wall like a real one, or get flung into the sky? The hits and pass rules below are in `cpp/hard_hits/hits.{hpp,cpp}`. They were committed before any hit was run.

## Pass rules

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

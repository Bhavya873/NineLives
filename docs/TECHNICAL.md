# Nine Lives: technical overview

How the project is specified and how it is built. `SPEC.md` is the binding specification
and the place to look for every number; this document explains the design and points at
the code. Paths are relative to the repository root.

## 1. What the system does

A car has ten cold-gas thrusters. A controller fires them so that a car thrown into the air
(off a ramp, a kick plate or a drop) turns upright and lands on its wheels. Three controllers
exist: a hand-written PD controller, a neural-network policy trained with PPO, and a Hybrid
that gives the nozzles to the policy only during an upset. The same Rust simulation runs in
three places:

| Consumer | Binding | Purpose |
|---|---|---|
| Rust tests and the eval runner | direct | correctness, baselines, fixed-seed evaluation |
| Python training (`python/ninelives`) | PyO3 module `ninelives_sim` (`crates/nl-py`) | PPO on batched simulations |
| The browser game (`web/`) | wasm-bindgen `Game` (`crates/nl-wasm`) | play, the training viewer |

The design rule that holds this together: physics, thruster forces, the air tank, events,
observations and rewards exist only in Rust, in `crates/nl-sim` and `crates/nl-rules` (the MuJoCo simulator in `cpp/` repeats the
physics rules, ADR-004). Python and TypeScript call into it and
never re-implement any of it.

That is today's state. MuJoCo will run training, evals and the browser game, and Rapier will be
removed ([ADR-004](adr/004-mujoco-simulator-in-cpp.md)).

## 2. Workspace layout

| Crate or folder | Contents |
|---|---|
| `crates/nl-rules` | world-free rules: configs, car state, conventions, courses, events, observation, reward, thrusters, tank, modes, scenarios, driver bot; no physics engine ([ADR-006](adr/006-rules-without-a-physics-engine.md)) |
| `crates/nl-sim` | the Rapier car, world and ground queries, and what flies a world: episodes, training, eval runs |
| `crates/nl-control` | the `Controller` trait, Off, Manual, PD, thruster allocation, AI, Hybrid |
| `crates/nl-policy` | policy JSON loader and the MLP forward pass |
| `crates/nl-py` | `BatchedSim` for training, eval helpers, `PdController` for a car from another simulator, `MujocoEpisodes` and `MujocoEval` for the rules on MuJoCo cars |
| `crates/nl-wasm` | `Game` (one player car) and `Crowd` (the training viewer) |
| `python/ninelives` | Gymnasium/SB3 adapter, training, curriculum, eval, export, charts |
| `web/` | Vite + TypeScript + three.js game and training viewer |
| `configs/` | TOML for vehicle, modes, controllers, reward and scenarios; YAML for PPO runs |
| `courses/` | course JSON (playground, the Gauntlet (cut from the game, kept for sim and eval), the viewer's obstacle arena) |
| `cpp/` | the same car in MuJoCo (C++), used from Python as `ninelives_mujoco`; where it differs is in `adr/004-mujoco-simulator-in-cpp.md` |

## 3. Conventions

- SI units everywhere. Angles are radians in code and degrees only in config comments and UI.
- World frame: right-handed, +Y up, gravity (0, −9.81, 0), the same as three.js.
- Body frame: +X forward, +Y up, +Z right, origin at the body origin, which is the configured
  centre of mass (§5.1 covers the training offset).
- Rotation signs follow the right-hand rule: roll about +X raises the left side, yaw about +Y
  turns the nose left, pitch about +Z raises the nose.
- Physics step `dt = 1/120 s`; the controller runs every second step (60 Hz) and its throttles
  are held in between (`crates/nl-rules/src/conventions.rs`).
- Nozzle order `L_FL L_FR L_RL L_RR S_FL S_RL S_FR S_RR B_L B_R`; wheel order `FL FR RL RR`.
- `f32` in the simulation, the policy and wasm.

## 4. Determinism

Training, evaluation and the browser must agree bit for bit, so:

- Rapier, which the game and default training use today, is built with `enhanced-determinism`.
- All randomness is `ChaCha8Rng` seeded from an episode or world seed. Each purpose uses its own
  stream of that seed (randomization, sensor noise, course generation, driver bot, Stage E knocks,
  stage choice, wind), so adding a draw in one place never shifts another.
- Transcendental functions that feed decisions (`acos` for tilt, `exp` for the valve lag) use
  `libm`, whose results do not depend on the platform.
- No iteration over hash maps in simulation logic.
- A golden trace (2000 scripted steps, `crates/nl-sim/src/golden_trace.rs`) is hashed natively
  and in Node through wasm; both must match `crates/nl-sim/tests/golden/flat_drive.json`. The
  trace runs on frozen copies of the configs in `crates/nl-sim/tests/golden/`, so tuning the
  live configs does not change the hash; only a change to the simulation code does.
- `World::snapshot` and `World::restore` serialize the whole world with serde and postcard, under
  a format version (`SNAPSHOT_FORMAT_VERSION`). Controllers keep their own state outside the
  world and are not part of a snapshot.

## 5. Simulation (`crates/nl-sim`)

### 5.1 Vehicle body

The chassis is one dynamic rigid body: an 1800 kg box (half-extents 2.1 × 0.45 × 1.0 m) with
chamfered bottom edges so the nose rides up curved walls, plus a thin roof box so a roof contact
can be told apart from a body contact. Mass and inertia are set explicitly (about
(850, 3250, 2900) kg·m² for roll, yaw and pitch) instead of being derived from the colliders,
which have zero density (`build_chassis_body` in `crates/nl-sim/src/car.rs`).

`chassis.center_of_mass_offset_m` moves the centre of mass away from the body origin. It is 0 in
the game and in evaluation; training randomizes it by up to ±0.1 m per axis.

### 5.2 Wheels and driving

The wheels are Rapier's `DynamicRayCastVehicleController`: four suspension rays at
(±1.3, 0, ±0.85) m, radius 0.34 m, rest length 0.3 m and 0.2 m of travel, with spring and damping
given per kg of car mass. A wheel counts as touching only if its ray hits and the car is upright
enough, because the rays point down in the body frame and would hit things above an inverted car.
The wheel update is skipped while the car is upside down.

The drive model (`Car::engine_and_brake` and `engine_force_limit_n` in `car.rs`, `[drive]` in
`configs/vehicle.toml`):

- All-wheel drive. Each wheel's engine force is the throttle times
  `min(max_engine_force_per_wheel_n, max_engine_power_w / (4 · |v|))`: 7.2 kN per wheel at low
  speed, then constant power (800 kW) above about 28 m/s, so acceleration falls with speed as in
  a real car. The engine stops pushing at 103 m/s (371 km/h), reached in about 16 s; 0–100 km/h
  takes 2.0 s (research R2a). Boost fades out below 110 m/s: with Arcade's double thrust and
  unlimited air the car tops out at 108.7 m/s (391 km/h).
- Pulling back brakes while rolling forward and reverses below 0.5 m/s (reverse is capped at
  8 m/s). Braking is an impulse per wheel per step, about 1.1 g in total.
- With no pedal pressed, a small brake impulse (about 0.04 g) stands in for rolling resistance and
  engine braking.
- Tyre grip is Rapier's `friction_slip` (1.9, raised from 1.3 for the 2 s launch: a full-lock
  circle at 20 m/s peaks at about 1.57 g, and lateral grip at 100 m/s is about 1.67 g). Rapier's raycast wheels do not read collider friction, so the ground's
  friction coefficient only matters when the body itself scrapes.
- Steering turns the front wheels only, at most 3 rad/s, within a limit that shrinks from 0.5 rad
  when stopped to 0.25 rad at 50 m/s.

Air drag acts along each body axis, `F_i = −0.5 · ρ · CdA_i · |v_air| · v_air,i`, with `v_air`
the velocity through the (possibly windy) air in the body frame and CdA = 0.6, 8.0 and 5.5 m² for
front, top and side. It acts at a centre of pressure behind and above the centre of mass, so a
side wind turns the nose into the wind and leans the car downwind.

The chassis has Rapier continuous collision detection (`chassis.ccd_enabled`, on): at 100 m/s the
car moves 0.83 m per physics step, more than the roof box is thick. The wheels are raycasts, so
their contact does not depend on CCD; `tests/roadster_drive.rs` checks that all four rays hold at
100 m/s over floor seams and a ramp's kinks with CCD off and on, and that CCD stops a car at a wall.
`cargo run --release -p nl-sim --example drive_target` measures the roadster targets (0–100 km/h,
top speed, steering and lateral grip at 50–100 m/s, wheel stability at 100 m/s), and the driver bot
holds speed and line up to 55.6 m/s (`tests/driver_bot.rs`).

`cargo run --release -p nl-sim --example drive_feel` prints the 0–100 km/h time, top speed (also
with Boost held, per mode), braking distance and full-lock turn behaviour, for tuning these values.

### 5.3 Thrusters

Each nozzle has a body-frame position, a unit direction (the push on the car, opposite to the
exhaust) and a maximum force in Realistic mode:

| Nozzles | Direction | Max force | Main role |
|---|---|---|---|
| `L_*` at (±1.6, −0.3, ±0.85) | +Y | 12 kN each | lift, roll, pitch |
| `S_*` at (±1.4, +0.5, ±1.0) | ±Z, inwards | 4 kN each | roll, yaw, sideways |
| `B_*` at (−2.1, 0, ±0.4) | +X | 8 kN each | boost, yaw |

The 6 × 10 matrix `B` of full-throttle force and torque (`τ = r × F`) has rank 6, but the
achievable forces and torques are limited by one-sided thrust (no nozzle pushes down or
backwards), throttle bounds of 0 to 1, valve lag and the air left. Rank 6 does not mean any
combined demand, such as strong lift while braking a roll, can be met.

Each valve opens with a first-order lag (`Valves::update` in `crates/nl-rules/src/thrusters.rs`):

    u_eff ← u_eff + (u_cmd − u_eff) · (1 − exp(−dt / τ)),  τ = 0.03 s

`apply_nozzle_forces` then adds `u_eff · F_max · thrust_scale · tank_gate` along each nozzle's
direction at its position, both rotated into the world frame, with `add_force_at_point`.

**Thruster interlock** (`World::thrusters_locked`, `[thrusters.interlock]`): while the car is
steady on the ground (tilt ≤ 25°, centre of mass ≤ 1 m up, |ω| ≤ 2.5 rad/s, |v_y| ≤ 3 m/s) the
controller's throttles are replaced by zeros. Hop and Boost still fire. It exists because trained
policies learned to idle thrust while parked. No save is ever cut, because a falling, tilted or
spinning car is not steady.

### 5.4 Throttle pipeline and step order

`World::step_car` runs these steps once per physics step:

1. Driver input, then the Hop and Boost update (`HopBoost::update`).
2. Feed-forward throttles. Hop puts `hop_ff` on the four lift nozzles for `hop_s`. Boost puts
   `boost_ff` on both boost nozzles while held, scaled by `boost_speed_share`, which fades it to
   zero between 50 and 60 m/s of forward speed.
3. The controller's held throttles, or zeros if the interlock holds.
4. `u_cmd = clamp(u_ff + u_ctrl, 0, 1)` (`combine_throttles`).
5. Valve lag, drag, nozzle forces (scaled by mode and tank gate) and the wheels
   (`Car::prepare_physics_step`).
6. The Rapier step.
7. The tank pays for this step's thrust, then refills if allowed.
8. Course triggers (checkpoints, finish, kick plates), then events.

During a Hop the controller cannot lower lift below `hop_ff`, but it can add the remaining
throttle on any lift nozzle and use the other six freely.

### 5.5 Air tank and modes

Air use is `ṁ = F / v_e` with exhaust speed `v_e = 600 m/s`, so full lift (48 kN) uses 80 kg/s
(`crates/nl-rules/src/tank.rs`). Thrust fades linearly to zero over the last 2% of the tank instead
of cutting off (`AirTank::thrust_gate`). The tank refills at 20 kg/s while at least three wheels
touch and no air has been used for 0.5 s; this rate is a gameplay concession.

That is the constant air model, the default. MuJoCo's `--car reported` can instead fly the
pressure model (`configs/pressure_air.toml`, SPEC 7.5): `AirTank::flow` then takes the gate and
exhaust speed from `PressureAir::nozzle_flow` (`crates/nl-rules/src/pressure_air.rs` and
`cpp/src/pressure_air.cpp`), from the air left and the chassis' height, and `cpp/` gives the gas
its weight and the drag its air density. Its choice and numbers are part of the modes text, so
`physics_hash` covers them.

| | Realistic | Arcade |
|---|---|---|
| Thrust scale | 1.0 | 2.0 |
| Tank | 260 kg | unlimited (air used is still counted) |
| Hop | 0.75 lift for 0.40 s, 1.5 s cooldown | 0.75 lift for 0.35 s, 0.8 s cooldown |

### 5.6 Events

The world queues events and the caller drains them (`crates/nl-rules/src/events.rs`):

- **Airborne** starts when no wheel touches and ends when any wheel touches.
- **Upset** starts after 0.3 s airborne or above 60° of tilt.
- **Save**: during an upset, four wheels down, tilt < 15° and |ω| < 1.5 rad/s, held for 0.5 s. It
  carries the touchdown spin and fall speed, and a landing quality: the heading error against the
  last take-off from the wheels, and the share of forward speed kept 0.5 s after touchdown.
- **Peak g**: the raw per-tick seat g (`GLoad::raw_g`, before the 0.1 s filter) is maxed over a stunt
  window from `AirborneStart` to 0.5 s after the touchdown that ends the airtime, resets at the next
  take-off, a respawn and a placement, and goes out in `Save.peak_g` and `HudField.PeakGLoad`. Every
  wasm event is 5 floats (`FLOATS_PER_EVENT`); Save's fifth is `peak_g`, the others pad 0.
- **Hard landing**: a suspension compression of 0.95 or more within 0.2 s of a touchdown.
- **Crash**: a body or roof contact faster than 6 m/s along the contact normal, any roof contact
  above 120° of tilt, more than 100° of tilt for 2 s, or leaving the course bounds. A contact with
  the flat floor is judged on its true normal (straight up): Rapier's box-box manifold sometimes
  reports a tipped normal for the car's bevelled edge, which turned a car sliding at 50 m/s into a
  "46 m/s impact" (244 of the R2c baseline's 1,295 crashes).
  The solver gets the same fix: `nl-sim/src/floor_hook.rs` puts the true vertical normal back on a
  tipped chassis-versus-floor contact (top face only), so a 1.6 m/s rear-edge touchdown no longer
  becomes a 7 m/s bounce and a -8.8 rad/s yaw.
- **Scrape** (wasm `EventKind` 15): a body contact that is underbody (0.05 m inside the lower face),
  with its normal within 30° of body up, at most 4 m/s along it, with the tilt under 25°. Numbers in
  `configs/approach.toml`. It never counts toward a crash and reports once per scrape.
- **TooSlowFallback** (`EventKind` 16): a clean entry onto a piece below its `v_complete_min_m_s`.
  `traversal.rs` keeps a `PieceTraversal` per pass (entry tick, entry speed, `Approach`: heading,
  lateral offset, pitch, roll, wheels down, `clean`, `reason`) judged against `approach.toml`; it is
  read by tests, the HUD hint and the survival metric and never makes the car immune.

In the game a crash freezes the wreck and the car respawns at the last checkpoint after 1.5 s. In
training a crash ends the episode.

### 5.7 Courses

Courses are JSON (schema version 1, `crates/nl-rules/src/course.rs`). They are checked strictly
(field ranges, at most 200 pieces, unknown fields refused, errors that name the piece and the
field) and built into static colliders (`course_build.rs`). Ramps, kickers and corkscrews are
single curved trimeshes with Rapier's internal-edge fix, because separate convex segments stopped
cars on their seams. A half loop is a half circle of road the car rides up and over; its road is
slick (friction 0.1) because the loop's 6 g bottoms out the suspension and the body scrapes. Checkpoints, the finish and kick plates are trigger boxes tested against the
path of the centre of mass since the last step, so a fast car cannot step over a 0.5 m line. A
generator (`course_gen.rs`, `configs/pieces.json`) builds random straight training courses from
the same pieces, including "flip plates": named presets of linear and angular impulse that throw
the car into front flips, back flips, barrel rolls and flat spins.

Piece geometry follows `docs/contracts/ramp-curvature.md`: curved pieces have an entry radius of
at least 110 m (a design load of 3.9 g at 200 km/h against the bump stop's measured 4.2 g), so a
ramp is `R · angle` long, and no two neighbouring segments meet at more than 1.2°. Jump lips stay
at 8° or less. A wall with a ramp is a table top (ramp, deck, ramp down), a gap can hold a catch
pit (sloped floor, exit slope), and bumps are as long as their height needs for 4.6° faces. The
generator lays each run-out past the farthest landing at 55.6 m/s (`flight_distance_m`) and
`pieces.json` publishes `v_complete_min_m_s` per piece. The suspension has a bump stop
(`[wheels] bump_stop_*`): past 0.14 m of compression an extra spring of 300 (m/s²)/m per kg joins.

### 5.8 Wind and disturbances

Wind is a steady mean in a horizontal direction plus Ornstein–Uhlenbeck gusts on each horizontal
axis, stepped exactly (`g ← a·g + σ·√(1 − a²)·N(0, 1)`, `a = e^(−dt/τ)`) from its own random
stream (`wind.rs`). The levels are Off, Breeze (5 m/s) and Storm (15 m/s). A Chaos knock is a
random linear impulse of up to 8 kN·s plus an angular impulse of up to 3 kN·m·s; training
Stage E uses it.

## 6. Controllers (`crates/nl-control`)

Every controller implements:

```rust
pub trait Controller {
    fn reset(&mut self, seed: u64);
    fn act(&mut self, ctx: &ControlCtx) -> [f32; NOZZLE_COUNT]; // throttles in [0, 1]
}
```

`ControlCtx` holds the driver input, the `CarState` (gravity direction, angular and linear
velocity in the body frame, height, wheel contacts, thrust scale, tank gate) and the observation
built from it. Runners call `act` when `World::is_control_step()` is true and pass the result to
`World::set_controller_throttles`.

For a control program that runs apart from the simulator, `link/` encodes `ControlCtx` as a state
message and the throttles as a command message (`docs/control-link.md`). Nothing sends them yet.

### 6.1 PD

PD (`pd.rs`, gains in `configs/controllers.toml`) builds a wanted body-frame wrench and lets the
allocation turn it into throttles. It stays silent while the car drives on its wheels.

- **Attitude.** With `a` the body axis that should point up (body +Y, tipped by any pitch wish)
  and `up_des = −g_dir_body`, the error is `e = a × up_des`. The wanted angular acceleration is
  `α = kp·e − kd·(ω − ω_wish)`, capped at 25 rad/s² for the passenger, and the torque is `I·α`,
  with `I` the body-axis inertia. The gains follow the tilt: one pair while roughly upright,
  a stiffer pair once tumbling, blended linearly in between (`tumble_blend_start_deg` to
  `tumble_blend_end_deg`).
  Near upside down the cross product has no direction, so PD picks a roll. A car already spinning
  towards upright fast enough to make it the long way round is allowed to continue.
- **Vertical braking.** When falling faster than 4 m/s and lower than `max(3 m, 1.3·d_stop + 1 m)`,
  with `d_stop = (v² − v_t²) / (2a)`, `v_t` the target descent speed and `a` the net braking
  acceleration available, it asks for `F_y = m(g + kv(v_down − v_t))`.
- **Sideways damping.** `F_z = −m · kv_lat · v_z` before touchdown.
- **On the ground, tipped over.** Roll torque times a ground gain, plus a side-booster push, to
  roll back onto the wheels.
- **Air control.** Above 3 m and upright, the driver's steer asks for a yaw rate and the throttle
  for a nose-down pitch.

### 6.2 Allocation

`Allocator` (`allocation.rs`) solves the bounded least-squares problem

    minimise ‖W(B·u − w)‖² + λ‖u‖²  subject to 0 ≤ u ≤ 1

by projected gradient descent with a fixed iteration count and a step of `1/L`, where `L` comes
from a Gershgorin bound on the largest eigenvalue. It is warm-started from the previous control
step's answer. Each row of `B` is scaled to 1 at its strongest nozzle and then weighted, with
torque rows weighing more than force rows. The target is divided by the mode's thrust scale but
not by the tank gate: dividing by the fading gate would drive every nozzle to full throttle as the
tank runs dry.

`docs/control-upgrade-audit.md` lists what this allocation leaves out (valve lag, Hop and Boost
headroom, the tank gate, the interlock, the centre of mass under randomization). The legacy PD
baseline that any change is judged against is in `results/control_upgrade/`.

With `[allocation] model = "actuator_aware"` PD instead plans with the actuator predictor
(`crates/nl-rules/src/actuator_model.rs`). `World::actuator_state` copies the valves, tank and
Hop/Boost timers, and `ActuatorState::predict` steps those copies through the next two physics
steps with the same functions as `World::step_car`. It returns the mean push about the true
centre of mass, the Hop/Boost part of it, the saturated nozzles, the air used and the interlock.
The allocation aims the interval's mean push at PD's wrench on top of Hop and Boost, and keeps
each nozzle within the headroom they leave. `Pd::last_allocation` reports what PD asked for,
what is predicted and the difference. Under latency (domain randomization) an episode passes no
predictor, because the valves then get an older command, so PD falls back to the legacy
allocation. Training hands PD the same state (`TrainingEnv::actuator_state`), so a Hybrid or
residual policy learns over the PD the game ships.

PD's numbers and `lag_compensation` are tuned together by `python -m ninelives.tune_pd`, a
CMA-ES search over how hard PD pushes (never when it acts) on tuning seeds 2,000,000+, scored
on success with a cost for air used over the bumps strip; candidates are then checked on the
validation seeds (`docs/EXPERIMENTS.md`, 2026-10-27).

### 6.3 AI

`Ai` (`ai.rs`) runs the exported policy on the observation and maps each action `a ∈ [−1, 1]` to
the throttle `(a + 1) / 2`. The forward pass (`crates/nl-policy`) normalizes the observation with
the saved running mean and variance, clips it, and runs the MLP (two hidden layers of 128 with
tanh). It is deterministic: it uses the mean action.

### 6.4 Hybrid

`HybridGate` (`hybrid.rs`) gives the nozzles to the AI when the tilt passes the upset angle (60°)
and back to PD once the car has settled the way a save requires (four wheels down, tilt < 15°,
spin < 1.5 rad/s, held for 0.5 s). It latches, so a bounce never flips control back and forth.
Being airborne alone does not hand over: PD lands ordinary jumps well, and handing those to the
AI cost Stage D success. The game, both eval runners and training share this gate, so the shipped
controller is judged under the rule it runs.

The gate also applies the policy envelope (`envelope.rs`, `PolicyEnvelope::is_outside`): when the
body forward speed is above `[hybrid] policy_max_speed_m_s` (55 m/s unless raised) or a saturating
observation value is on its clamp bound, `update` reports PD in control, `policy_out_of_envelope()`
is true, and `Game::hud()[HudField.PolicyOutOfEnvelope]` (27) is 1. The latch keeps running by its
normal rules meanwhile. The wasm `Game` computes the flag with the same function, so native, wasm,
the crowd and the eval agree. Raise the limit only after logging a Hybrid eval at that speed.

## 7. Reinforcement learning

### 7.1 Batched environment

`BatchedSim(n_envs, config_json, seed, threads=None)` (`crates/nl-py`) owns N independent episodes and steps
them in parallel with rayon. With `threads`, `step` splits them into that many equal blocks
(sizes differ by at most one) on a pool of its own; training passes the number of performance
cores. Results do not depend on `threads`. Actions arrive as an N × 10 array in [−1, 1]. An environment that
ends returns its terminal observation in `info` and its reset observation in `obs`. Each finished
episode is reported as a JSON row with the same fields as the eval results. Python reads no
physics files: the TOML texts are passed in as one JSON config.

#### Training and eval on MuJoCo

`simulator: mujoco` in a training YAML, or `--simulator mujoco` for `ninelives.eval`, flies the
same rules on MuJoCo cars (`adr/004`). The default is `rapier` for now. Each physics step:

1. Rust (`MujocoEpisodes.begin_physics_step`) applies the thruster interlock and returns the
   throttles and which cars still step (a car whose episode ended sits out).
2. C++ (`ninelives_mujoco.Batch.step`) steps those cars on a fixed pool of threads, which take
   them a few at a time, with the GIL released, one `mjModel` and `mjData` per car, allocating
   nothing, and writes one row of floats per car: pose, velocities (and the velocities the step
   started from, which impact speed is judged on), wheel contacts, suspension, valves, tank and
   body contact points.
3. Rust (`finish_physics_step`) puts each row into that car's `World` and runs the rules that
   follow a Rapier step (`crates/nl-sim/src/world/external.rs`).

Observations, rewards and episode ends are therefore one piece of code, and a test feeds Rapier's
own state, as rows, through this path and requires bit-identical results. The `World` is never stepped by
Rapier, but its ground queries (height, terrain probes, landing view) still answer from Rapier.
Both modules declare the row's layout and Python refuses a mismatch; tests on each side find every
field through that declaration, so C++ cannot write and Rust cannot read in another order.

Each car's MuJoCo arena is 1 MiB (the default is about 15 MB). In the 3,000 violent drops of
`cpp/tests/test_batch.cpp` a car used at most 41 KB (40,672 bytes, MuJoCo 4.2.0), and 62 KB (62,088
bytes) in the same drops on a course with solids (the test prints both). A car with no room left for
contacts or constraints, or whose simulation diverges, raises an error naming it, which stops the
run. A MuJoCo stack overflow instead ends the process.

Supported: stages A to F, domain randomization with wind (§7.5), the policy, PD or Hybrid in eval,
and the policy alone in training. Residual control, Hybrid training and play moments are refused with a
message.

A placement also carries the car's wind (mean speed, gust size, gust time constant and direction) and
the seed of its gusts. A Chaos knock, a shove (§7.5) and a kick plate's push travel in the command row, so C++
applies them; Hop and Boost are already in the command's throttles. Each contact in the state row says
whether it is on a course solid, which is how the rules see a car row being hit.

With randomization, Rust draws the car and hands it to C++ with the car's placement, one row per
car (`CAR_FIELDS`, checked like the state row). `Batch.place` applies it before the reset: the
model is copied back from the untouched compiled one, the chassis link's inertial frame and the
geoms' friction are set, and `mj_setConst` recomputes what MuJoCo derives from them. A plain car
that follows a plain car is left alone, so results without randomization are unchanged. Rows'
velocities are the centre of mass's, which a drawn car has away from the chassis origin.

An eval can record its runs as MCAP files (`--record`, [recording.md](recording.md)).

**Courses.** An episode's course (`crates/nl-rules/src/course_solids.rs`) reaches that car's world
when it is placed. For a course with solid pieces the car's model is compiled again with them;
every other car copies the one compiled at the start. Slippery patches are no geoms and compile
nothing: before each step the simulator gives each tyre the friction of the patch under its wheel
([SPEC §7.11](../SPEC.md)). Each physics step takes one command row per car (`COMMAND_FIELDS`:
the ten throttles, pedal, steer, and a push, from a flip plate, a knock or a shove, as an impulse
and an angular impulse). Unsupported pieces are refused by name. Stage D's generated courses leave out the pieces whose hits cannot be trusted
([research/hard-hits.md](research/hard-hits.md#course-pieces)). What a reset costs and the speeds
of Stages A, D and F are in `results/mujoco_stage_d_speed.json`
(`python -m ninelives.measure_course_speed`).

Speeds are in `results/mujoco_batch_speed.json` (`python -m ninelives.measure_mujoco_batch`).

`MujocoEval.from_plans` flies the same episodes with a throttle table per car in place of a
controller, and a seed may repeat. The save planner (`python/ninelives/save_planner.py`) uses it
to search one bad start for commands that land it (docs/EXPERIMENTS.md, "Which bad starts can be
saved").

### 7.2 Observation

43 values, defined once in `crates/nl-rules/src/obs.rs` (`OBS_SPEC`), each clamped to a stated
range:

| Index | Content |
|---|---|
| 0–2 | world-down in the body frame |
| 3–5 | angular velocity, body frame |
| 6–8 | linear velocity, body frame |
| 9 | height above the ground (ray from the centre of mass, capped at 20 m) |
| 10–17 | wheel contacts and suspension compressions |
| 18–20 | air fraction, thrust scale, unlimited air |
| 21–23 | Hop active, Hop time left, Boost active |
| 24–25 | driver throttle and steer |
| 26–30 | terrain height 2–10 m ahead along the heading |
| 31–40 | the previous commanded throttles |
| 41–42 | the heading error: sin and cos of the nose's yaw from the take-off heading, both 0 with no heading to keep (`landing::heading_error_sin_cos`) |

The schema hash is FNV-1a 64 over every field's name and range. The trainer, the exporter and the
browser all check it before trusting a policy.

### 7.3 Episodes and stages

`Episode` (`episode.rs`) is the one place where success, failure and the time limit are decided.
It applies the per-episode randomization, a latency queue (the valves receive the throttles of
0–2 control steps ago), sensor noise on what controllers see, the driver bot's input and the
scheduled knocks.

| Stage | Start | Success |
|---|---|---|
| A, drop | 1.5–8 m up, tilt up to 180°, spin up to 6 rad/s, moving | four wheels down for 1 s with quiet throttles |
| B, tip-over | lying on its side | back on four wheels without touching the roof |
| C, hop | driving at 5–25 m/s, Hop over an optional car row | a save after the hop, no row touched |
| D, course | a generated course with the driver bot | reach the finish |
| E, chaos | A, C or D plus 1–3 knocks | the base stage's success after every knock |
| F, flight | 5 m before a strong flip plate at 10–28 m/s | land and hold, heading within 30° |

Stages C, D and F also fail an episode whose landing turned more than 30° away from the take-off
heading.

### 7.4 Reward

Per control step, with weights in `configs/reward.toml`: tilt and spin costs; an air cost (the
tank share used, or the summed throttle with unlimited air); a cost for airtime beyond 0.5 s; a
smoothness cost on throttle changes; a passenger g-load cost above 3 g; and a cost for every step
spent unsettled after the first touchdown. Events add a save bonus scaled by landing quality, −10
for a crash and −1 per hard landing; success adds +5 plus the share of the tank left. There is no
survival bonus. Paying for being alive teaches a policy to hover, which the
`configs/train/hover-*.yaml` experiment demonstrates.

### 7.5 Domain randomization and outside forces

Drawn per episode from its own seed: mass and inertia ×0.9–1.1, centre-of-mass offset ±0.1 m,
per-nozzle force ×0.85–1.15, valve τ 0.02–0.06 s, latency 0–2 control steps, observation noise,
ground friction 0.6–1.2, wind up to Storm, thrust scale 1–2, unlimited air with probability
0.4 (otherwise a 150–350 kg tank), tyre grip ×0.6–1.2, and one nozzle stuck shut with
probability 0.1. `[randomization.vary]` switches each part off. Eval leaves it all off unless
`--dr` is given. The reported car's tank range is scaled by its own tank
([reported-car.md](reported-car.md)). `python -m ninelives.robustness_sweep` instead changes one thing at a time
(`configs/robustness.toml`) and finds where each controller starts to fail.

`[outside_forces]` adds wind and shoves to any stage on MuJoCo, apart from randomization: one
strength from 0 to 1, with wind and shoves each switchable. The wind is the Storm level times
the strength, from a direction drawn per episode, and replaces the randomized wind. A shove is
one physics step's push on a random point of the body box, up to the `[chaos]` sizes times the
strength: at most one at a drawn time, one in a flip and one just before a touchdown
([adr/004](adr/004-mujoco-simulator-in-cpp.md#outside-forces)). Neither is observed.
`python -m ninelives.outside_force_sweep` scores PD and the Hybrid on Stages A to F at each
strength of `configs/outside_force_sweep.toml`.

### 7.6 Training

Training uses PPO from Stable-Baselines3 (`python/ninelives/train.py`):
- 64 environments, 512 steps each per update, batch 4096, 10 epochs;
- learning rate 3e-4 decaying linearly, γ 0.99, GAE λ 0.95;
- two hidden layers of 128 with tanh;
- observations and rewards normalized by `VecNormalize`;
- throttle means that start at the closed end (`initial_action_bias: -1`).

A curriculum raises Stage A's tilt and spin limits in five levels and unlocks later stages when
the current one passes an eval bar at a 1M-step checkpoint. Unlocked stages keep being sampled, so
earlier skills are not forgotten. With `controller: hybrid`, PD flies inside the simulator, and
each AI stretch between the gate's hand-over and its release is one episode for the policy. Every
run is logged in `docs/EXPERIMENTS.md`.

### 7.7 Export

`python -m ninelives.export` writes `models/policy.json`: the observation schema hash, the
normalizer's mean, variance and clip, every layer's weights (row-major, out × in) and activation,
and the action mapping. A parity test runs 1000 random observations through SB3 and through the
Rust forward pass and requires a maximum difference below 1e-4. Up to eight evenly spaced
checkpoints are exported for the training viewer. `--onnx` also converts a policy file to ONNX
for other runtimes, with the normalization and both clips inside the graph.

## 8. Evaluation

`cargo run --release -p nl-control --example eval -- --controller pd --stage A --mode realistic
--episodes 1000 --seed 0` and `python -m ninelives.eval` run the same Rust episode code and give
identical rows. Results go to `results/eval_<controller>_<stage>_<mode>.json`, one row per
episode: success, saves, crash cause, air used, peak tilt, touchdown spin and fall speed, hard
landings, whether the body or roof touched anything, heading error, speed kept, settle time
(from the first contact and from the landing) and air left. Each file also carries
`physics_hash`, `controller_config_hash`, `policy_hash` and `git_sha` (`nl_rules::provenance`, FNV-1a),
so a result can be matched to the settings it ran on; `--out <dir>` picks the folder.

The row's touchdown spin and fall speed are those just before the landing. A car that starts in
the air lands at its first contact; one that starts with a driver lands at the end of its first
flight longer than `events.upset_airborne_s`, and reports null if it has none (SPEC §10).
`settle_time_s` counts from the first contact in both cases. `settle_after_landing_s` counts from
the landing, or from the first contact in a run with none, and is what 8.3 judges.

Seeds are split into blocks:
0–999 (the spent M7 tests), 1,000,000–2,999,999 for validation and tuning, 3,000,000–3,000,999
for the one-time final test, 28,400,000–28,400,999 for the published scores of the reported car,
28,500,000–28,500,999 for the first idea record ([ideas.md](ideas.md)), 28,740,000–28,740,999 for
the proposed settle time limit (8.3), 28,610,000–28,610,999 for the mirror test and
28,630,000–28,630,099 for `python -m ninelives.whole_chain`. Generated scenarios (stage G,
[training-setup.md](training-setup.md#scenarios-stage-g)) train on 10,000,000–19,999,999 and
validate on 20,000,000–29,999,999; higher seeds are kept for the exam. Controllers are compared
on identical seeds.

### 8.1 The landing judge on known endings

`python/tests/staged_endings.py` holds 24 endings with the verdict the rules give each, 12 that
must pass and 12 that must fail, committed before any was run. `test_staged_endings.py` flies
them on the MuJoCo path, or feeds the rules hand-made rows where physics cannot reach the state
(an exact underbody speed, a hold broken for one step, a wheel held up with three down), and
checks that each run reached the state it names. All 24 verdicts came out as written, so no
rule changed and no score moved.

Each ending also has a clean landing verdict (8.3), written from the limits and committed before
the endings were flown for it: 8 are clean and 16 are not, and all 24 came out as written.

The wheel held up by thrust is rolled 30°: up to 25° of tilt (and under the interlock's other
limits) the thrusters are cut on a parked car. Its firing nozzle also breaks the quiet-throttle
rule, so the four-wheel rule on its own is checked by the two holds broken for one step.

| Rule | Must pass | Must fail |
|---|---|---|
| Body or roof hit over 6 m/s | corner hit at 5.9 m/s | corner hit at 6.1 m/s, underbody at 6.1 m/s, one corner first at 9 m/s |
| Scrape and hard landing are not crashes | underbody scrape at 3.5 m/s, springs bottom out | |
| Roof touch upside down | | slow touch on the roof, roof landing with an empty tank |
| Tilted past 100° for over 2 s | 1.9 s | 2.1 s |
| Four wheels down for 1 s, unbroken, within 8 s | hold from 1.05 s before the limit, hold broken once then held, one wheel corner first | hold from 0.95 s before, broken with under 1 s left, a wheel held up, on its side |
| Quiet throttles (the interlock counts) | level 1 m drop, empty tank, parked asking for thrust | spinning on its wheels with thrusters firing |
| Heading under 30° (Stage F, not A) | A turned 31°, F turned 29° | F turned 31° |

### 8.2 Left against right

`ninelives.mirror` mirrors the car's state, the 43 observations, the 10 nozzles, the 4 wheels,
steady wind and the drawn car (gusts come from a seed and cannot be mirrored).
`python -m ninelives.measure_mirror` flies 1,000 mirrored pairs, seeds 28,610,000 to
28,610,999, Stage A realistic without sensor noise, and writes `results/mirror_test.json`.

The tolerance is the largest change of any car, until it first touches, when each tick takes 2
MuJoCo steps instead of 1 (median and 99th percentile in brackets). The gap is the largest
distance between a car and the mirror image of its twin over the same stretch.

| | Tolerance, fixed throttles | Gap, fixed throttles | Tolerance, PD | Gap, PD |
|---|---|---|---|---|
| Position (m) | 0.88 (0.037, 0.40) | 0 | 0.55 (0.040, 0.35) | 3.8e-6 |
| Angle (rad) | 1.76 (0.020, 0.58) | 0 | 0.17 (0.017, 0.094) | 1.9e-7 |
| Speed (m/s) | 5.7 (0.065, 0.95) | 0 | 1.26 (0.18, 0.57) | 2.1e-6 |
| Spin (rad/s) | 23.9 (0.053, 6.1) | 0 | 0.85 (0.057, 0.36) | 2.1e-6 |

No gap is above its tolerance. The fixed-throttle tolerance is loose because uneven throttles
spin some cars so fast that a tumbling body depends strongly on the step; its gap is exactly 0.
(Those pairs were first flown while looking into that tolerance, before it was committed.)

| Landing rate | Original | Mirrored | Won by one side only (original, mirrored) | Mirrored minus original, paired 95% |
|---|---|---|---|---|
| PD | 74.5% | 74.4% | 1, 0 | −0.1 points (−0.3 to +0.1) |
| Shipped AI | 68.3% | 68.0% | 71, 68 | −0.3 points (−2.6 to +2.0) |

The AI does not fly a car and its mirror image alike (139 pairs of 1,000 end differently), but
neither side lands more often. This is only reported; nothing was retrained.

Open, below the tolerance: the contact of the wheels is not exactly mirrored. In the one PD pair
that ended differently (seed 28,610,715: the original lands, the mirrored car crashes), a one-off
replay (not in the JSON) with exactly mirrored commands gives identical states until the wheels
first touch, and states 0.029 m/s apart on that step. PD's own throttles differed by about 1e-6 there, and the flights
were 0.17 m/s apart on that step. The cause is not established. A replay from the state just
before the touch showed MuJoCo listing the mirrored car's contacts in reverse order, which is a
lead, not a proof.

### 8.3 Clean landings

Success says a run landed, not how well. A **clean landing** is a run that succeeded and also
kept every limit below, so a soft, straight landing is told from one that only just counts. The
score is the share of all runs. The success rule (SPEC §9.5), the reward, training, the keep
rule and the compare verdict do not read it. [landing-examples.md](landing-examples.md) shows
it on the endings of 8.1.

| Limit | A clean landing has | Where the number comes from |
|---|---|---|
| Hard landing | none | `vehicle.toml` `events.hard_landing_compression` |
| Heading error | up to 30°, on every stage; a run with no heading to judge passes | `scenarios.toml` `episode.max_landing_heading_error_deg` |
| Body or roof | touched nothing on any step | no number |
| Spin just before touchdown | up to 1.5 rad/s; a run with no flight passes | **proposed**: `vehicle.toml` `events.save_max_spin_rad_s` |
| Settle time | up to 2.8 s from the landing (from the first contact in a run with no flight), compared in whole physics steps; a run that never settled fails | **proposed**: `configs/clean_landing.toml` |

The two proposed limits are for the owner to choose. No limit for spin at touchdown existed;
the borrowed one was made for a car at rest. The owner chose on 2027-01-02 that the settle time
counts from the landing (`settle_after_landing_s`, §8), so a driven car's start drop, drive and
jump are not settling. The settle limit is the 95th percentile (nearest rank) of PD's settle
times, counted that way, on the landings that keep the other four limits, rounded up to 0.1 s:
the reported car, Limited air, Stages A and F pooled, seeds 28,740,000 to 28,740,999 (426
landings on A and 40 on F). `python -m ninelives.measure_clean_landings --settle-limit` works it
out again and writes `results/clean_landing_settle_limit.json`.

`ninelives.clean_landing` is the one judge. A MuJoCo eval report gives `landing_scores`, the runs
table has `body_touched`, `settle_after_landing_s` and `clean_landing`, and `compare_policies`
gives each batch's counts
and the gap in clean landings with its 95% interval, worked out as the success gap is; it calls
the gap "clearly lower" only if the whole interval is below 0. A report made before rows had
`body_touched` or `settle_after_landing_s` reads "not measured".

`python -m ninelives.measure_clean_landings` writes `results/clean_landings.json`, on seeds
28,400,000 to 28,400,999 with the reported car (no policy was trained on it):

| Stage, controller | Landings | Clean landings |
|---|---|---|
| A, PD | 831 | 398 |
| A, Hybrid | 814 | 405 |
| F, PD | 69 | 28 |
| F, Hybrid | 100 | 45 |

- On Stage A most rejected landings touched with the body or roof (PD: 400 of 831).
- **The settle limit does not weigh the stages alike.** It rejects 21 of PD's 831 landings on A
  and 35 of PD's 69 on F. One number serves both, and 426 of the 466 landings it comes from are
  on Stage A.

## 9. Browser game

`Game` (`crates/nl-wasm/src/lib.rs`) wraps one `World`, the controllers and the loaded policy.
`tick(input)` advances exactly one physics step from a packed 4-byte input (throttle, steer and
16 button bits). On control steps it runs the controller, OR-ing together the buttons pressed
since the last one so a quick tap is not lost. The page reads poses, nozzle throttles, HUD values
and drained events as flat `Float32Array`s, whose layouts are checked at start-up
(`checkWasmLayout` in `web/src/game/main.ts`).

The loop (`web/src/game/game-loop.ts`) collects real time and spends it in fixed 1/120 s ticks, at most
8 per frame. The renderer blends the last two physics poses, so motion is smooth at any frame
rate. Rendering (`web/src/render`), input (`web/src/ui/keyboard.ts`) and the HUD (`web/src/ui`) are
separate modules. The look is an outdoor test track in daylight: a sky dome, sun and sky light, concrete ground and fog (SPEC 11.4).
The game flies the Hybrid by default (PD, with the trained policy taking over past 120 degrees of tilt and handing back above the 55 m/s envelope; `?controller=pd` flies PD alone and skips loading the policy), shows the keys at all times,
pauses on Esc, and gives the player nine lives, one lost per crash.

The training viewer (`web/viewer.html`) flies every stage at once: Stage A (flat arena), Stage B, the
obstacle arena, Stage D and Stage F, each with one wasm `Crowd` per exported checkpoint on the same
episodes (one labelled row of translucent cars per checkpoint, plus a table of landings and crashes).
Each stage runs in its own Web Worker (`web/src/viewer/stage-worker.ts`) and posts pose snapshots; the page
(`main.ts`, `stage-panel.ts`) only draws, one scissor viewport per stage in one canvas, blending between
the last two snapshots (`snapshot-clock.ts`). Every car is flown by the Hybrid (`build_controller("hybrid", ...)`,
the hand-over from `controllers.toml`) with the checkpoint as its AI. `Crowd::for_stage` covers Stage A
drops (flat and the obstacle arena), Stage B, and Stage D and F on a generated course (`episode::course_for_stage`, one
course per crowd, drawn from `course_shapes()`); a tab, a panel title, the keys 1-5 or `?arena=` focuses one.
`cargo run --release -p nl-wasm --example viewer_rates` flies the same crowds natively and records the
landing rates (`results/baseline_2026-10/viewer_landing_rates.json`).

### 9.1 MuJoCo in the browser (bench)

`web/bench/` measures whether MuJoCo (`@mujoco/mujoco` 4.2.0, single-thread build) is fast and small
enough for the game. It is a page of its own, served by the dev server and left out of the production
build. The game still runs on Rapier and will move to MuJoCo ([ADR-004](adr/004-mujoco-simulator-in-cpp.md)).

**No limit was missed** on the machine below, with these results (`results/mujoco_browser.json`,
2026-12-30, Apple M1 Pro, macOS (darwin 27.0.0), headless Chromium 156.0.8078.4):

| | full speed | 4x CPU slowdown | limit | |
|---|---|---|---|---|
| steps/s per car, 1 car | 69,171 | 15,718 | at least 120 | met |
| steps/s per car, 8 cars | 8,108 | 1,989 | at least 120 | met |
| steps/s per car, 64 cars | 979 | 219 | at least 120 | met |
| frames/s, one car drawn | 60 | 60 | at least 59 | met |
| frame work, p95 | 3.1 ms | 4.3 ms | at most 16.7 ms | met |
| load to first compiled car | 155 ms | 122 ms | none | |
| wasm heap, 1 / 8 / 64 cars | 17 / 132 / 968 MB | the same | none | |

| download | raw | gzip |
|---|---|---|
| MuJoCo wasm (limit 2.5 MB gzip: **met**) | 5.86 MB | 1.67 MB |
| MuJoCo JS loader | 0.16 MB | 0.04 MB |
| both | 6.02 MB | 1.71 MB |
| the Rapier game's release wasm, for comparison | 2.99 MB | 1.10 MB |

What the numbers mean, and do not:

- **Memory is the problem to solve before many cars run in a browser.** Each car takes about 15 MB,
  nearly all of it MuJoCo's arena at its default size (the scene sets none), so 64 cars need about
  1 GB. A phone may refuse that. No smaller arena was tried.
- **The slowdown did not reach the worker** (measured 1.00x in the worker, 4.07x on the page's main
  thread). The slowed speeds were therefore timed on the main thread, and the slowed frame test and
  load time had a full-speed worker.
- The speeds time `mj_step` alone, on flat ground, with the car rolling on four wheels. They leave out
  the car's own rules (valves, air, drag, steering), the controller and the tracks.
- Load time is local serving from the dev server, not a network download, and varied from about
  100 to 160 ms between runs.
- The computer was busy (one-minute load average 7.4 at the start, 9.5 at the end).
- Not tested: any phone, WebKit and Safari (Playwright's WebKit is not installed here), Firefox,
  the multi-thread build and a custom MuJoCo build.

The scene (`web/bench/car-scene.xml`) is the C++ simulator's, with the config's suspension springs
(compression damping, no bump stop) and a start pose. Rebuild it after a car or config change, then
measure again:

```bash
PYTHONPATH=build/cpp/python python -m ninelives.mujoco_bench_scene   # needs cpp/ built and ninelives_sim
cd web && node scripts/measure-mujoco-browser.mjs                    # rewrites results/mujoco_browser.json
```

To read it on a phone on the same network, after `npm ci` and `npm run wasm`:

```bash
cd web && npx vite --host
```

Open `http://<this computer's network address>:5173/bench/` on the phone (Vite prints the address as
`Network:`). While it runs, anyone on that network can reach the dev server.

## 10. Testing

| Layer | What is tested |
|---|---|
| Rust (`cargo test --workspace`) | sign tests for every nozzle force and torque, valve step response, tank flow, driving (acceleration, power limit, Boost limit, grip, braking), events, courses, observation layout and hash, reward terms, episode rules, PD and Hybrid on flip plates and courses, determinism, the golden trace, snapshot round trips |
| Python (`pytest python/tests`) | the environment against Gymnasium's checker, config overrides, the curriculum, export parity |
| C++ (`ctest --test-dir build/cpp`, `python/tests/test_mujoco_batch.py`) | the MuJoCo car against hand-worked values, including angular momentum, thruster impulse, energy through drops and slides, and smaller steps (`test_conservation.cpp`); the batch: identical results on any number of threads, no allocation while stepping, contacts, errors; also run under AddressSanitizer, UndefinedBehaviorSanitizer and ThreadSanitizer (which does not see inside the prebuilt MuJoCo library) |
| Web (`npm run test:wasm`, Playwright) | the wasm golden trace, the Game API, HUD text and toasts; in a real browser: driving, the Hybrid by default and the `?controller=pd` switch, drop tests, pause, hearts, the training viewer in both arenas |

The lints are clippy with `-D warnings`, ruff, ESLint and Prettier.

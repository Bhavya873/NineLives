# The control link (version 1)

The messages between the simulator and a control program, as between two computers in a car. On each control step (60 times a simulated second) the simulator sends a **state message** and the program answers with a **command message**.

The code is `crates/nl-control/src/link/`. Nothing sends these messages yet: this version defines only their bytes.

## Reading a message

- All numbers are little-endian. `u8`, `u16`, `u64` are unsigned integers, `i8` is a signed (two's complement) byte, `f32` and `f64` are IEEE 754 floats. `type[n]` is n values in a row.
- There is no padding. A value's offset is in bytes from the start of the message and is not always a multiple of its size.
- A flag is one byte, 0 or 1.
- Lengths are fixed: a state message is 1310 bytes, a command message 72.
- A part that may be missing has a flag in front of it. Its bytes are there either way and are all zero when the flag is 0, so no offset ever moves.

## Conventions

- **World:** right-handed, +Y up.
- **Body frame** of the car: origin at the centre of mass, +X forward, +Y up, +Z right.
- **Rotation signs** (right-hand rule): roll about +X is positive when the left side rises, yaw about +Y when the nose turns left, pitch about +Z when the nose rises.
- **Nozzle order** (every list of ten): `L_FL, L_FR, L_RL, L_RR, S_FL, S_RL, S_FR, S_RR, B_L, B_R`. L is lift, S side, B boost; FL is front left, RR rear right.
- **Wheel order:** FL, FR, RL, RR.

## The examples

Three messages are committed as bytes in `crates/nl-control/tests/control_link/v1/`. The last columns of the tables give what each byte range holds in them. These are made-up values chosen to be told apart, not figures of the car.

| file | what it shows |
|---|---|
| `state_full.bin` | A state with thruster state, pressure air model and landing view |
| `state_bare.bin` | A state with none of them |
| `command.bin` | The command answering `state_full.bin` |

In a list, `0…` means this and every later value is zero.

## Header (both messages)

| offset | type | name | unit | meaning | state_full | state_bare | command |
|---|---|---|---|---|---|---|---|
| 0 | `bytes[4]` | `magic` | - | The ASCII letters `NLCL` | NLCL | NLCL | NLCL |
| 4 | `u16` | `version` | - | Format version | 1 | 1 | 1 |
| 6 | `u16` | `kind` | - | 1 state, 2 command | 1 | 1 | 2 |
| 8 | `u64` | `sequence` | - | Counts the state messages sent; a command repeats the one it answers | 4321 | 7 | 4321 |
| 16 | `f64` | `time_s` | s | Simulated time, never clock time; a command repeats it | 72.5 | 0.5 | 72.5 |

## State message

The state message carries the simulator's **exact state**, which a real car cannot know. In training and eval episodes, `state` and `observation` can carry the episode's sensor noise. The car's mass and inertia are not in the message.

### Driver input

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 24 | `i8` | `input.throttle` | 1/127 | + forward | Driver's throttle: -127 full brake or reverse, 127 full | 100 | 0 |
| 25 | `i8` | `input.steer` | 1/127 | + left | Driver's steering: -127 full right, 127 full left | -50 | 0 |
| 26 | `u16` | `input.buttons` | bits | see Buttons | Buttons held down | 8195 | 0 |

#### Buttons

Bit 0 is the lowest. Bits 14 and 15 are not used.

| bit | button |
|---|---|
| 0 | Hop |
| 1 | Boost |
| 2 | Chaos (a random knock) |
| 3 | Reset to the last checkpoint |
| 4 | Manual nozzle L_FL |
| 5 | Manual nozzle L_FR |
| 6 | Manual nozzle L_RL |
| 7 | Manual nozzle L_RR |
| 8 | Manual nozzle S_FL |
| 9 | Manual nozzle S_RL |
| 10 | Manual nozzle S_FR |
| 11 | Manual nozzle S_RR |
| 12 | Manual nozzle B_L |
| 13 | Manual nozzle B_R |

### Car state

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 28 | `f32[3]` | `state.gravity_dir_body` | unit vector | x, y, z (body) | World-down seen from the car | 0.36, -0.8, 0.48 | 0, -1, 0 |
| 40 | `f32[3]` | `state.angular_velocity_body_rad_s` | rad/s | roll, yaw, pitch (body x, y, z) | Angular velocity | 1.5, -2.5, 3.5 | 0, 0, 0 |
| 52 | `f32[3]` | `state.linear_velocity_body_m_s` | m/s | x, y, z (body) | Velocity of the centre of mass | 21, -4.5, 0.75 | 0, 0, 0 |
| 64 | `f32` | `state.height_m` | m | - | Straight down from the centre of mass to what is below, at most 20 | 6.25 | 0.625 |
| 68 | `u8[4]` | `state.wheel_contact` | flag | FL, FR, RL, RR | 1 where the wheel touches the ground | 1, 0, 1, 0 | 1, 1, 0, 0 |
| 72 | `f32` | `state.mode_thrust_scale` | × | - | The mode's thrust over Realistic's | 2 | 1 |
| 76 | `f32` | `state.tank_gate` | × | - | Share of its thrust the tank still allows: 0 to 1, a little above 1 high up with the pressure air model | 0.875 | 1 |

### Observation

The 43 numbers the trained policy reads, each clamped to its range. The layout's fingerprint is `9cfb7c4a8a03a228`.

| offset | type | name | unit | range | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 80 | `f32` | `observation.gravity_dir_body.x` | unit vector | -1 to 1 | World-down, body x | 0.015625 | 0 |
| 84 | `f32` | `observation.gravity_dir_body.y` | unit vector | -1 to 1 | World-down, body y | 0.03125 | 0 |
| 88 | `f32` | `observation.gravity_dir_body.z` | unit vector | -1 to 1 | World-down, body z | 0.046875 | 0 |
| 92 | `f32` | `observation.ang_vel_body.x` | rad/s | -30 to 30 | Roll rate | 0.0625 | 0 |
| 96 | `f32` | `observation.ang_vel_body.y` | rad/s | -30 to 30 | Yaw rate | 0.078125 | 0 |
| 100 | `f32` | `observation.ang_vel_body.z` | rad/s | -30 to 30 | Pitch rate | 0.09375 | 0 |
| 104 | `f32` | `observation.lin_vel_body.x` | m/s | -60 to 60 | Forward speed | 0.109375 | 0 |
| 108 | `f32` | `observation.lin_vel_body.y` | m/s | -60 to 60 | Speed along the car's up axis | 0.125 | 0 |
| 112 | `f32` | `observation.lin_vel_body.z` | m/s | -60 to 60 | Speed to the right | 0.140625 | 0 |
| 116 | `f32` | `observation.height` | m | 0 to 20 | Straight down from the centre of mass | 0.15625 | 0 |
| 120 | `f32` | `observation.wheel_contact.fl` | flag | 0 to 1 | Wheel FL touches | 0.171875 | 0 |
| 124 | `f32` | `observation.wheel_contact.fr` | flag | 0 to 1 | Wheel FR touches | 0.1875 | 0 |
| 128 | `f32` | `observation.wheel_contact.rl` | flag | 0 to 1 | Wheel RL touches | 0.203125 | 0 |
| 132 | `f32` | `observation.wheel_contact.rr` | flag | 0 to 1 | Wheel RR touches | 0.21875 | 0 |
| 136 | `f32` | `observation.suspension_compression.fl` | share of travel | 0 to 1 | Spring FL pushed in | 0.234375 | 0 |
| 140 | `f32` | `observation.suspension_compression.fr` | share of travel | 0 to 1 | Spring FR pushed in | 0.25 | 0 |
| 144 | `f32` | `observation.suspension_compression.rl` | share of travel | 0 to 1 | Spring RL pushed in | 0.265625 | 0 |
| 148 | `f32` | `observation.suspension_compression.rr` | share of travel | 0 to 1 | Spring RR pushed in | 0.28125 | 0 |
| 152 | `f32` | `observation.air_fraction` | share of tank | 0 to 1 | Air left; 1 when air is unlimited | 0.296875 | 0 |
| 156 | `f32` | `observation.thrust_scale` | × | 0 to 3 | The mode's thrust over Realistic's | 0.3125 | 0 |
| 160 | `f32` | `observation.unlimited_air` | flag | 0 to 1 | The tank never runs out | 0.328125 | 0 |
| 164 | `f32` | `observation.hop_active` | flag | 0 to 1 | A Hop is pushing | 0.34375 | 0 |
| 168 | `f32` | `observation.hop_time_left` | s | 0 to 1 | Push left in the Hop | 0.359375 | 0 |
| 172 | `f32` | `observation.boost_active` | flag | 0 to 1 | Boost is held | 0.375 | 0 |
| 176 | `f32` | `observation.driver_throttle` | share of full | -1 to 1 | + forward | 0.390625 | 0 |
| 180 | `f32` | `observation.driver_steer` | share of full | -1 to 1 | + left | 0.40625 | 0 |
| 184 | `f32` | `observation.terrain_probe.2m` | m | -20 to 20 | Ground height over the centre of mass, 2 m ahead | 0.421875 | 0 |
| 188 | `f32` | `observation.terrain_probe.4m` | m | -20 to 20 | Ground height over the centre of mass, 4 m ahead | 0.4375 | 0 |
| 192 | `f32` | `observation.terrain_probe.6m` | m | -20 to 20 | Ground height over the centre of mass, 6 m ahead | 0.453125 | 0 |
| 196 | `f32` | `observation.terrain_probe.8m` | m | -20 to 20 | Ground height over the centre of mass, 8 m ahead | 0.46875 | 0 |
| 200 | `f32` | `observation.terrain_probe.10m` | m | -20 to 20 | Ground height over the centre of mass, 10 m ahead | 0.484375 | 0 |
| 204 | `f32` | `observation.prev_action.l_fl` | throttle | 0 to 1 | Last commanded throttle, L_FL | 0.5 | 0 |
| 208 | `f32` | `observation.prev_action.l_fr` | throttle | 0 to 1 | Last commanded throttle, L_FR | 0.515625 | 0 |
| 212 | `f32` | `observation.prev_action.l_rl` | throttle | 0 to 1 | Last commanded throttle, L_RL | 0.53125 | 0 |
| 216 | `f32` | `observation.prev_action.l_rr` | throttle | 0 to 1 | Last commanded throttle, L_RR | 0.546875 | 0 |
| 220 | `f32` | `observation.prev_action.s_fl` | throttle | 0 to 1 | Last commanded throttle, S_FL | 0.5625 | 0 |
| 224 | `f32` | `observation.prev_action.s_rl` | throttle | 0 to 1 | Last commanded throttle, S_RL | 0.578125 | 0 |
| 228 | `f32` | `observation.prev_action.s_fr` | throttle | 0 to 1 | Last commanded throttle, S_FR | 0.59375 | 0 |
| 232 | `f32` | `observation.prev_action.s_rr` | throttle | 0 to 1 | Last commanded throttle, S_RR | 0.609375 | 0 |
| 236 | `f32` | `observation.prev_action.b_l` | throttle | 0 to 1 | Last commanded throttle, B_L | 0.625 | 0 |
| 240 | `f32` | `observation.prev_action.b_r` | throttle | 0 to 1 | Last commanded throttle, B_R | 0.640625 | 0 |
| 244 | `f32` | `observation.heading_error.sin` | - | -1 to 1 | Sine of the nose's yaw from the take-off heading, + turned left | 0.65625 | 0 |
| 248 | `f32` | `observation.heading_error.cos` | - | -1 to 1 | Cosine of it; sine and cosine are both 0 with no heading to keep | 0.671875 | 0 |

### Thruster state

What decides what the nozzles push next. The flag is 0 when the simulator has none to give, for example in an episode with latency, where the valves will get an older command. A stuck nozzle reads as healthy there.

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 252 | `u8` | `has_actuators` | flag | - | 1 when the thruster state below is there; else all of it is zero | 1 | 0 |

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 253 | `f32[10]` | `actuators.valves` | 0 to 1 | nozzle order | How open each valve is | 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5 | 0… |
| 293 | `f32` | `actuators.hop_boost.hop_time_left_s` | s | - | Push left in the Hop | 0.25 | 0 |
| 297 | `f32` | `actuators.hop_boost.hop_cooldown_left_s` | s | - | Wait before the next Hop | 0.75 | 0 |
| 301 | `u8` | `actuators.hop_boost.boost_active` | flag | - | Boost was held on the last physics step | 1 | 0 |
| 302 | `f32` | `actuators.tank.air_kg` | kg | - | Air left | 150.5 | 0 |
| 306 | `f32` | `actuators.tank.air_used_kg` | kg | - | Air used since the tank was made | 109.5 | 0 |
| 310 | `f32` | `actuators.tank.idle_s` | s | - | Time since air was last used | 0.125 | 0 |

The mode:

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 314 | `f32` | `actuators.mode.thrust_scale` | × | - | Multiplies every nozzle's push | 2 | 0 |
| 318 | `u8` | `actuators.mode.unlimited_air` | flag | - | The tank never runs out | 0 | 0 |
| 319 | `f32` | `actuators.mode.tank_capacity_kg` | kg | - | Air in a full tank | 300 | 0 |
| 323 | `f32` | `actuators.mode.refill_kg_s` | kg/s | - | Refill rate | 35 | 0 |
| 327 | `u8` | `actuators.mode.refill_min_wheels` | wheels | 0 to 4 | Wheels on the ground needed to refill | 3 | 0 |
| 328 | `f32` | `actuators.mode.refill_delay_s` | s | - | Time without thrust before refilling | 0.5 | 0 |
| 332 | `f32` | `actuators.mode.empty_fade_fraction` | share of tank | - | Thrust fades to zero over this last share | 0.02 | 0 |
| 336 | `f32` | `actuators.mode.hop_ff` | 0 to 1 | - | Throttle a Hop adds to the four lift nozzles | 0.8 | 0 |
| 340 | `f32` | `actuators.mode.hop_s` | s | - | How long a Hop pushes | 0.45 | 0 |
| 344 | `f32` | `actuators.mode.hop_cooldown_s` | s | - | Time from one Hop's start to the next | 1.5 | 0 |
| 348 | `f32` | `actuators.mode.hop_min_air_kg` | kg | - | Air a Hop needs | 12 | 0 |
| 352 | `f32` | `actuators.mode.boost_ff` | 0 to 1 | - | Throttle Boost adds to the two boost nozzles | 0.9 | 0 |

The car now, and where each nozzle is:

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 356 | `u8` | `actuators.boost_held` | flag | - | The driver holds Boost | 0 | 0 |
| 357 | `f32` | `actuators.boost_share` | 0 to 1 | - | Share of Boost left at this speed | 0.625 | 0 |
| 361 | `u8` | `actuators.wheels_down` | wheels | 0 to 4 | Wheels touching the ground | 2 | 0 |
| 362 | `u8` | `actuators.thrusters_locked` | flag | - | The interlock cuts the controller's throttles | 1 | 0 |
| 363 | `f32` | `actuators.altitude_m` | m | world y | Height of the centre of mass above sea level | 7.5 | 0 |
| 367 | `f32` | `actuators.valve_time_constant_s` | s | - | The valves' first-order lag | 0.04 | 0 |
| 371 | `f32` | `actuators.exhaust_speed_m_s` | m/s | - | Exhaust speed of the constant air model | 550 | 0 |
| 375 | `f32[3]` | `actuators.full_push_body_n.L_FL` | N | x, y, z (body) | Push of L_FL at full throttle in a ×1 mode | 100, 200, 300 | 0… |
| 387 | `f32[3]` | `actuators.full_push_body_n.L_FR` | N | x, y, z (body) | Push of L_FR at full throttle in a ×1 mode | 1100, 1200, 1300 | 0… |
| 399 | `f32[3]` | `actuators.full_push_body_n.L_RL` | N | x, y, z (body) | Push of L_RL at full throttle in a ×1 mode | 2100, 2200, 2300 | 0… |
| 411 | `f32[3]` | `actuators.full_push_body_n.L_RR` | N | x, y, z (body) | Push of L_RR at full throttle in a ×1 mode | 3100, 3200, 3300 | 0… |
| 423 | `f32[3]` | `actuators.full_push_body_n.S_FL` | N | x, y, z (body) | Push of S_FL at full throttle in a ×1 mode | 4100, 4200, 4300 | 0… |
| 435 | `f32[3]` | `actuators.full_push_body_n.S_RL` | N | x, y, z (body) | Push of S_RL at full throttle in a ×1 mode | 5100, 5200, 5300 | 0… |
| 447 | `f32[3]` | `actuators.full_push_body_n.S_FR` | N | x, y, z (body) | Push of S_FR at full throttle in a ×1 mode | 6100, 6200, 6300 | 0… |
| 459 | `f32[3]` | `actuators.full_push_body_n.S_RR` | N | x, y, z (body) | Push of S_RR at full throttle in a ×1 mode | 7100, 7200, 7300 | 0… |
| 471 | `f32[3]` | `actuators.full_push_body_n.B_L` | N | x, y, z (body) | Push of B_L at full throttle in a ×1 mode | 8100, 8200, 8300 | 0… |
| 483 | `f32[3]` | `actuators.full_push_body_n.B_R` | N | x, y, z (body) | Push of B_R at full throttle in a ×1 mode | 9100, 9200, 9300 | 0… |
| 495 | `f32[3]` | `actuators.lever_body_m.L_FL` | m | x, y, z (body) | From the true centre of mass to L_FL | 1.1, 1.2, 1.3 | 0… |
| 507 | `f32[3]` | `actuators.lever_body_m.L_FR` | m | x, y, z (body) | From the true centre of mass to L_FR | 2.1, 2.2, 2.3 | 0… |
| 519 | `f32[3]` | `actuators.lever_body_m.L_RL` | m | x, y, z (body) | From the true centre of mass to L_RL | 3.1, 3.2, 3.3 | 0… |
| 531 | `f32[3]` | `actuators.lever_body_m.L_RR` | m | x, y, z (body) | From the true centre of mass to L_RR | 4.1, 4.2, 4.3 | 0… |
| 543 | `f32[3]` | `actuators.lever_body_m.S_FL` | m | x, y, z (body) | From the true centre of mass to S_FL | 5.1, 5.2, 5.3 | 0… |
| 555 | `f32[3]` | `actuators.lever_body_m.S_RL` | m | x, y, z (body) | From the true centre of mass to S_RL | 6.1, 6.2, 6.3 | 0… |
| 567 | `f32[3]` | `actuators.lever_body_m.S_FR` | m | x, y, z (body) | From the true centre of mass to S_FR | 7.1, 7.2, 7.3 | 0… |
| 579 | `f32[3]` | `actuators.lever_body_m.S_RR` | m | x, y, z (body) | From the true centre of mass to S_RR | 8.1, 8.2, 8.3 | 0… |
| 591 | `f32[3]` | `actuators.lever_body_m.B_L` | m | x, y, z (body) | From the true centre of mass to B_L | 9.1, 9.2, 9.3 | 0… |
| 603 | `f32[3]` | `actuators.lever_body_m.B_R` | m | x, y, z (body) | From the true centre of mass to B_R | 10.1, 10.2, 10.3 | 0… |
| 615 | `u8` | `actuators.has_pressure_air` | flag | - | 1 when the mode has the pressure air model; else its bytes are zero | 1 | 0 |

The pressure air model (`docs/reported-car.md`):

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 616 | `f32` | `actuators.mode.pressure_air.full_density_kg_m3` | kg/m³ | - | Gas density in a full tank | 416 | 0 |
| 620 | `f32[3]` | `actuators.mode.pressure_air.tank_centre_m` | m | x, y, z (body) | Where the gas weighs, from the body frame's origin | -0.3, 0.1, 0.2 | 0… |
| 632 | `f32` | `actuators.mode.pressure_air.regulator_pressure_pa` | Pa | - | Pressure the regulator feeds the nozzles | 3000000 | 0 |
| 636 | `f32` | `actuators.mode.pressure_air.gas_constant_j_per_kg_k` | J/(kg·K) | - | Specific gas constant of the tank's gas | 297 | 0 |
| 640 | `f32` | `actuators.mode.pressure_air.exit_area_ratio` | - | - | Nozzle exit area over throat area | 4 | 0 |
| 644 | `f32` | `actuators.mode.pressure_air.vacuum_thrust_coefficient` | - | - | Thrust over (nozzle pressure × throat area) with no outside pressure | 1.5 | 0 |
| 648 | `f32` | `actuators.mode.pressure_air.flow_coefficient` | - | - | Choked mass flow = this × pressure × throat area / √(R × temperature) | 0.7 | 0 |
| 652 | `f32` | `actuators.mode.pressure_air.lowest_pressure_ratio` | - | - | Nozzles push only above this many outside pressures | 2.5 | 0 |
| 656 | `f32` | `actuators.mode.pressure_air.full_thrust_per_throat_pa` | Pa | - | Thrust over throat area, regulator pressure at sea level | 4800000 | 0 |
| 660 | `f32` | `actuators.mode.pressure_air.atmosphere.sea_level_pressure_pa` | Pa | - | Outside pressure at sea level | 100000 | 0 |
| 664 | `f32` | `actuators.mode.pressure_air.atmosphere.sea_level_temperature_k` | K | - | Outside temperature at sea level | 288 | 0 |
| 668 | `f32` | `actuators.mode.pressure_air.atmosphere.lapse_rate_k_per_m` | K/m | - | Temperature fall per metre of height | 0.005 | 0 |
| 672 | `f32` | `actuators.mode.pressure_air.atmosphere.top_m` | m | - | Above this the outside pressure stays as it is here | 10000 | 0 |
| 676 | `f32` | `actuators.mode.pressure_air.atmosphere.pressure_exponent` | - | - | pressure / sea level = (temperature / sea level) to this power | 5.25 | 0 |
| 680 | `u8` | `actuators.mode.pressure_air.curve_rows` | rows | 2 to 48 | Rows of the curve in use | 3 | 0 |
| 681 | `f32[144]` | `actuators.mode.pressure_air.curve` | kg/m³, Pa, K | 48 rows of density, pressure, temperature; emptiest first | The tank's gas as it empties; unused rows are zero | 2, 30000, 70, 40, 900000, 105, 420, 50000000, 295, 0… | 0… |

### Landing view

Where an airborne car comes down if nothing but gravity acts on it. The flag is 0 on the ground, after a crash, and where the simulator did not fill it in.

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 1257 | `u8` | `has_landing` | flag | - | 1 when the landing view below is there; else all of it is zero | 1 | 0 |

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 1258 | `f32` | `landing.time_s` | s | - | Until touchdown; +infinity if nothing is hit within the forecast | 0.75 | 0 |
| 1262 | `f32` | `landing.gap_m` | m | world y | Centre of mass above the touchdown point; +infinity with no touchdown | 5.5 | 0 |
| 1266 | `f32[3]` | `landing.normal_body` | unit vector | x, y, z (body) | Surface normal at the touchdown; world-up with no touchdown | 0.6, 0.64, -0.48 | 0… |
| 1278 | `u8` | `landing.on_obstacle` | flag | - | The touchdown is on an obstacle top | 0 | 0 |
| 1279 | `f32[4]` | `landing.edge_m` | m | front, back, right, left of the car | From the touchdown to where the surface ends or steps, at most 6 | 1.5, 2.5, 3.5, 4.5 | 0… |
| 1295 | `u8` | `landing.limited_air` | flag | - | The mode's tank can run out | 1 | 0 |
| 1296 | `f32` | `landing.air_kg` | kg | - | Air left | 150.5 | 0 |

### Reserved for sensor readings

Nothing above this line is a sensor reading. Readings from modelled sensors get their own section here, apart from the exact state. Version 1 defines none, so the section is only its byte count. Adding readings needs a new version.

| offset | type | name | unit | axes or order | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|---|
| 1300 | `u16` | `sensors.byte_count` | bytes | - | Bytes of sensor readings that follow: always 0 in version 1 | 0 | 0 |

### Checksum

| offset | type | name | unit | meaning | state_full | state_bare |
|---|---|---|---|---|---|---|
| 1302 | `u64` | `checksum` | - | FNV-1a 64 of every byte before it | 0x03f3f28c8bcf946d | 0x62705ce5a2a8c254 |

## Command message

The header, ten throttles, the checksum. It repeats the `sequence` and `time_s` of the state message it answers, so that the delay and the lost messages can be counted. The simulator holds the throttles until the next command, and adds Hop's and Boost's own throttles on top, clamped to 1.

| offset | type | name | unit | axes or order | meaning | command |
|---|---|---|---|---|---|---|
| 24 | `f32[10]` | `throttles` | 0 to 1 | nozzle order | The controller's throttle for each valve | 0, 0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875, 1, 0.0625 |

| offset | type | name | unit | meaning | command |
|---|---|---|---|---|---|
| 64 | `u64` | `checksum` | - | FNV-1a 64 of every byte before it | 0xddb54fb858c02614 |

## The checksum

FNV-1a 64 over every byte before the checksum. Start with `0xcbf29ce484222325`. For each byte: xor it into the hash, then multiply by `0x100000001b3`, keeping the low 64 bits. The hash of the single letter `a` is `0xaf63dc4c8601ec8c`.

## What is refused

A receiver checks in this order and stops at the first failure:

1. The message starts with `NLCL`.
2. `version` is the one it reads. This comes early because another version may lay out everything after it differently.
3. `kind` is the one it expects.
4. The length is that kind's.
5. The checksum matches.
6. The values: every flag is 0 or 1, every wheel count is at most 4, `curve_rows` is 2 to 48, `sensors.byte_count` is 0, every byte of a missing part and of an unused curve row is zero, and every throttle of a command is from 0 to 1 (so never NaN).

Other floats are carried bit for bit, infinities included. The Rust encoder refuses to write a message that would fail step 6.

## Changing the format

Anything that would make a program written from this page read a message wrongly needs a new `VERSION`: an offset, type, unit, axis, order, range, button bit, nozzle or wheel order, the observation layout or the meaning of a field. The new version gets its own example files; the old ones are never rewritten.

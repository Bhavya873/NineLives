# The reported car

A second car built from published figures for the October 2026 demo, beside the current
one. Pick it with `--car reported`; the current car stays the default.

```
python -m ninelives.eval --controller pd --simulator mujoco --car reported
python -m ninelives.eval --controller pd --simulator mujoco --car reported --air pressure
python -m ninelives.car_urdf --car reported      # assets/car/car_reported.urdf
python -m ninelives.measure_reported_car         # results/reported_car.json
python -m ninelives.measure_air_model            # results/air_model.json
```

Its files are `configs/vehicle_reported.toml`, `configs/modes_reported.toml` and
`assets/car/car_reported.urdf`. It flies on MuJoCo only. No policy has been trained on it.

It can be randomized (`--dr`, and `random_car` in a [training setup](training-setup.md)),
recorded (`--record`) and replayed like the current car. The ranges are the current car's,
except the tank: its range is the same share of this car's tank as `[randomization]`
`tank_capacity_kg` is of the current car's, so 150 to 350 kg of 260 kg becomes 144 to
337 kg of 250 kg.

## Confidence

| Label | Meaning |
|---|---|
| High | Reference data from a standards body |
| Medium | Tesla's vehicle engineering chief, quoted word for word or closely by an outlet |
| Low | An outlet's own statement, a figure read second hand, or our estimate |

Read on 31 December 2026. No figure here has been independently tested on a real car.

## Sources

| Id | Source |
|---|---|
| S1 | [Tesla North on the engineering chief's Hagerty interview](https://teslanorth.com/2026/10/16/tesla-roadster-moravy-hagerty-engineering-interview/) |
| S2 | [Drive Tesla, quoting the engineering chief's post of 21 October](https://driveteslacanada.ca/news/tesla-roadster-thrusters-production-lars-moravy-80kn/) |
| S3 | [CarBuzz, reveal report](https://carbuzz.com/new-tesla-roadster-debut-features-specs/) |
| S4 | [Jalopnik, reveal report](https://www.jalopnik.com/2288450/tesla-roadster-rereveal-new-design-production-plans-for-flying-car/) |
| S5 | [Torque News, quoting the engineering chief on the 200 L car](https://www.torquenews.com/11826/tesla-says-roadsters-thrusters-are-one-time-use-last-only-few-seconds-and-take-6-hours-refill) |
| S6 | [Wikipedia's Roadster article](https://en.wikipedia.org/wiki/Tesla_Roadster_(second_generation)), citing a Top Gear briefing video we did not watch |
| S7 | [Electrek, technical look](https://electrek.co/2026/10/15/an-updated-technical-look-at-teslas-kick-flipping-0-60-in-1s-next-gen-roadster/) |
| S8 | [Tesla North, reveal report](https://teslanorth.com/2026/10/15/tesla-roadster-reveal-rocket-thrusters-flight/) |
| S9 | [NIST Chemistry WebBook, nitrogen at 293.15 K](https://webbook.nist.gov/cgi/fluid.cgi?ID=C7727379&Action=Page) |
| S10 | [Wikipedia, cold gas thruster](https://en.wikipedia.org/wiki/Cold_gas_thruster) |
| S11 | [Roadster Flies, thruster arithmetic](https://roadsterflies.com/articles/roadster-thruster-math), a fan site |

Not read: the maker's own site, Paultan and Investing.com refused the request (HTTP 403),
and we did not open the videos or posts on X. So no source here is the maker's published
specification.

## Reported figures

| Figure | Reported | Source | Confidence |
|---|---|---|---|
| Mass | "just under 1,700 kilos", final figures to come | S1 | Medium |
| Tank of the rear-thruster car | 200 L of nitrogen, up to 10,000 psi | S1, S5 | Medium |
| Tank added on the flying car | 400 L, 600 L in all | S1 | Medium |
| Gas carried | 250 kg with 600 L | S3, S11 | Low |
| Thrust | "over 80 kN" | S1, S2 | Medium |
| Thrust is from the rear four | 80 kN at the four rear nozzles | S4, S7 (outlets, no quote) | Low |
| Lift compared with weight | more than 3 times, even at 2,500 kg | S2 | Medium |
| Layout of the flying car | 4 rear, 1 up at each corner, 2 at the front for yaw | S1, S4 | Medium |
| Wheelbase | 2,825 mm | S6 | Low |
| Width | about 2,000 mm | S6 | Low |
| Tyre grip | 1.26 g | S11, citing Paultan | Low |
| Drive | rear wheels, over 1 MW | S1 | Medium |
| Motor torque and gearing | over 1,400 N·m, 8.4 reduction | S1 | Medium |
| Cornering with fans | over 2 g from 0 to 50 mph | S1 | Medium |
| Downforce from the rear wing | up to 2 g above 200 mph | S1 | Medium |
| Top speed, flying car | over 230 mph (103 m/s) | S8 | Low |
| 200 L car's thrust lasts | about 5 s | S5 | Medium |
| 0 to 60 mph, timed at the reveal | 0.81 s, configuration not stated | S8 | Low |
| 0 to 60 mph, 200 L and flying cars | 0.85 s and 0.55 s (rollout subtracted) | S1 | Medium |

## Settings in `vehicle_reported.toml` and `modes_reported.toml`

"Current car" means the value is copied from `vehicle.toml` or `modes.toml` because nothing
we read gives it.

### Changed from the current car

| Setting | Value | From | Confidence |
|---|---|---|---|
| `dry_mass_kg` | 1700 | S1. Reading it as the mass without gas is our estimate | Low |
| `inertia_kg_m2` | 802.8, 3069.4, 2738.9 | Our estimate: the current car's, times 1700 / 1800 | Low |
| `mount_points_m` | x = ±1.4125, z = ±0.85 | x is half of S6's wheelbase; track z is our estimate | Low |
| `friction_slip` | 1.26 | S11 (the grip figure read as the friction coefficient) | Low |
| `max_engine_power_w` | 1000000 | S1, "over a megawatt" | Medium |
| `L_FL`, `L_FR`, `L_RL`, `L_RR` `max_force_n` | 20000 each | Our estimate: 80 kN of lift in all, which meets S2's "over 3 times" at 2,500 kg | Low |
| `B_L`, `B_R` `max_force_n` | 40000 each | S1, S4, S7: 80 kN from four rear nozzles, two to a slot | Low |
| `S_FL`, `S_FR` `max_force_n` | 4000 each | Our estimate: the current car's side nozzles | Low |
| `S_RL`, `S_RR` `max_force_n` | 0 each | S1, S4: no thruster there | Medium |
| `tank_capacity_kg` (both modes) | 250 | S3, S11 | Low |

### Kept, because nothing reported replaces them

| Settings | Value | From | Confidence |
|---|---|---|---|
| `exhaust_speed_m_s` | 600 | Our estimate. S10 gives 73 s of measured vacuum specific impulse for nitrogen, 716 m/s; at sea level it is less | Low |
| `half_extents_m` | 2.1, 0.45, 1.0 | Our estimate; the width agrees with S6 | Low |
| `roof_half_extents_m`, `underside_chamfer_m`, `ccd_enabled` | 1.2, 0.05, 0.8; 0.6, 0.3; true | Our estimate (current car) | Low |
| `air_density_kg_m3`, `drag_area_m2`, `center_of_pressure_offset_m` | 1.2; 0.6, 8.0, 5.5; -0.3, 0.1, 0.0 | Our estimate (current car) | Low |
| `radius_m`, `suspension_rest_length_m`, `suspension_max_travel_m` | 0.34, 0.3, 0.2 | Our estimate (current car) | Low |
| `suspension_stiffness_per_kg`, `suspension_compression_damping_per_kg`, `suspension_relaxation_damping_per_kg` | 50, 3.5, 5 | Our estimate (current car) | Low |
| `max_suspension_force_n`, `bump_stop_start_m`, `bump_stop_rate_per_kg`, `side_friction_stiffness` | 40000, 0.14, 300, 1 | Our estimate (current car) | Low |
| `max_engine_force_per_wheel_n` | 7200 | Our estimate (current car). S1's torque and gearing on a 0.34 m tyre give about 35 kN, more than the tyres' 21 kN | Low |
| `max_speed_m_s` | 103 | Current car; it agrees with S8's 230 mph | Low |
| `boost_max_speed_m_s`, `boost_fade_m_s`, `max_reverse_speed_m_s` | 110, 10, 8 | Our estimate (current car) | Low |
| `brake_impulse_per_wheel_n_s`, `rolling_resistance_impulse_per_wheel_n_s`, `reverse_below_speed_m_s` | 40, 1.5, 0.5 | Our estimate (current car) | Low |
| `max_angle_low_speed_rad`, `max_angle_high_speed_rad`, `high_speed_m_s`, `max_rate_rad_s` | 0.5, 0.25, 50, 3 | Our estimate (current car) | Low |
| `valve_time_constant_s` | 0.03 | Our estimate (current car) | Low |
| `position_m` of each nozzle | as in `vehicle.toml` | Our estimate: S1 and S4 say where, not at what distance | Low |
| `direction` of each nozzle | as in `vehicle.toml` | S1, S4: corners push up, front ones sideways, rear ones forward. Exact angles are our estimate | Low |
| `thrusters.interlock`: `max_tilt_deg`, `max_height_m`, `max_spin_rad_s`, `max_vertical_speed_m_s` | 25, 1, 2.5, 3 | Our estimate: a rule of the simulator, kept so both cars are judged alike | Low |
| `events`: `upset_airborne_s`, `upset_tilt_deg`, `save_tilt_deg`, `save_max_spin_rad_s`, `save_hold_s` | 0.3, 60, 15, 1.5, 0.5 | Our estimate: scoring rules, the same for both cars | Low |
| `events`: `crash_impact_speed_m_s`, `upside_down_tilt_deg`, `stuck_tilt_deg`, `stuck_s`, `out_of_bounds_y_m`, `respawn_delay_s` | 6, 120, 100, 2, -20, 1.5 | Our estimate: scoring rules | Low |
| `events`: `hard_landing_compression`, `hard_landing_window_s`, `speed_kept_delay_s`, `speed_kept_min_take_off_m_s` | 0.95, 0.2, 0.5, 3 | Our estimate: scoring rules | Low |
| `max_linear_impulse_n_s`, `max_angular_impulse_n_m_s`, `seat_offset_m`, `smoothing_s` | 8000, 3000; -0.2, 0.15, -0.35; 0.1 | Our estimate (current car) | Low |
| `thrust_scale`, `unlimited_air` | Realistic 1, false; Arcade 2, true | Our estimate: game modes | Low |
| `refill_kg_s`, `refill_min_wheels`, `refill_delay_s`, `empty_fade_fraction` | 20, 3, 0.5, 0.02 | Our estimate: a game concession. A real fill takes hours (S1, S5) | Low |
| `hop_ff`, `hop_s`, `hop_cooldown_s`, `hop_min_air_kg`, `boost_ff` | Realistic 0.75, 0.4, 1.5, 30, 1; Arcade 0.75, 0.35, 0.8, 30, 1 | Our estimate: pilot controls | Low |

### Shared with the current car (`car_model.toml`)

| Setting | Value | From | Confidence |
|---|---|---|---|
| `wheel.mass_kg`, `hub.mass_kg`, `hub.radius_m`, `hub.width_m` | 24.7, 4.304, 0.1, 0.03 | [Project Chrono's sedan](https://github.com/projectchrono/chrono/tree/eda8503dd7df4b36c7d4fd31ffe4ca19270b9943/data/vehicle/sedan), a different car | Low |
| `wheel.width_m`, `wheel.rim_radius_m` | 0.26, 0.23 | Our estimate | Low |

## Fitting the layout into the ten slots

The code has ten nozzles in a fixed order, and the observation is unchanged.

| Reported thruster | Slot |
|---|---|
| One under each corner, pushing up | `L_FL`, `L_FR`, `L_RL`, `L_RR` |
| Two at the front for yaw | `S_FL`, `S_FR` |
| Four at the rear | `B_L`, `B_R`, each standing for two |
| None | `S_RL`, `S_RR`, at zero force |

The last-throttle entries for `S_RL` and `S_RR` are still observed but drive nothing. Zero
force is now accepted by both config readers; negative and non-finite forces are refused.

## Do the figures agree?

Gas used per second is thrust over exhaust speed: 80,000 N / 600 m/s = 133 kg/s.

This section uses the constant air model's 600 m/s. [The pressure air
model](#the-pressure-air-model) asks the same questions with pressure and temperature.

Nitrogen at 20 °C (S9) weighs 333.8 kg/m³ at 5,000 psi and 494.7 kg/m³ at 10,000 psi.
So a full 200 L tank holds at most **99 kg**, and 600 L at most 297 kg.

These cannot all be true:

- **80 kN, "about 5 seconds" and a 200 L tank.** 99 kg lasts 0.74 s at 133 kg/s. Lasting
  5 s at 80 kN would need an exhaust speed of over 4,000 m/s, about five times what cold
  nitrogen reaches (S10). Either the 80 kN is a short peak that falls as the tank empties,
  or the 5 s is at about 12 kN.
- **250 kg and the 200 L tank.** 250 kg does not fit. It can only be the flying car's
  600 L, at about 7,100 psi.

These agree, or cannot be settled:

- **250 kg in 600 L** is within the 10,000 psi rating.
- **0.81 s to 60 mph** needs 33 m/s², 56 kN on 1,700 kg. Tyres at 1.26 g give 21 kN, so
  thrusters must give 35 kN: within 80 kN, using about 48 kg of gas.
- **"4 to 5 times the force the tyres can"** ([S11](https://roadsterflies.com/articles/roadster-thruster-math), quoting Fox Business) is 84 to 105 kN
  against 21 kN. "Over 80 kN" covers it only if it is well over.
- **More than 3 times the weight in lift** (S2) needs 74 kN at 2,500 kg or 50 kN at
  1,700 kg. No source gives the corner thrusters' own force.
- **1,700 kg** may or may not include the 250 kg of gas, and no source says. If it does,
  the dry car is 1,450 kg, the full one 1,700 kg and 80 kN is 4.8 times its weight. If it
  does not, the full car is 1,950 kg and 80 kN is 4.2 times its weight. The simulator
  takes the second reading. The constant air model weighs the gas as nothing, so its car
  is 1,700 kg full or empty.

## What the two cars do

From `results/reported_car.json`: the configs' figures, and PD on Stage A, Realistic, on
MuJoCo, 1,000 seeds (0 to 999).

| | Current | Reported | Reported is |
|---|---|---|---|
| Lift thrust to weight | 2.72 | 4.80 | better |
| Rear thrust to weight | 0.91 | 4.80 | better |
| Burn time, full lift | 3.25 s | 1.88 s | worse |
| Burn time, hover | 8.83 s | 8.99 s | better |
| Burn time, full rear | 9.75 s | 1.88 s | worse |
| PD success | 72.9 % | 82.1 % | better |
| PD crashes | 27.1 % | 17.9 % | better |
| Gas per save | 52.8 kg | 70.0 kg | |

The simulator lets the corner and rear thrusters fire together (160 kN, 0.94 s of gas);
no source says the real car can.

PD's gains were tuned on the current car and are used unchanged on both, so this is not
the best PD could do with either.

## The pressure air model

`--air pressure` is a second air model for this car, on MuJoCo only. The default,
`constant`, is unchanged, and the current car has only that one. Its numbers, each with a
source or marked "our estimate", are in [`configs/pressure_air.toml`](../configs/pressure_air.toml).

- **Gas has weight.** The car weighs 1,950 kg full and 1,700 kg empty. The gas is a point
  at the tank's centre, 0.3 m behind the dry car's centre of mass (our estimate), so mass,
  centre of mass and inertia change after every physics step. Crash speeds, the g-meter and
  shoves are judged about the centre of mass with the gas. Drag acts at the same point of the
  bodywork full or empty. Height, terrain probes and course markings are still read from the
  dry car's centre of mass, at most 3.8 cm away.
- **The tank cools as it empties.** Its gas follows nitrogen's constant-entropy curve from
  the NIST WebBook, with no heat from the walls. A full tank is 49 MPa (about 7,100 psi) at
  20 °C. Below about 111 K part of the nitrogen is liquid.
- **A regulator** holds the nozzles at 3.5 MPa (our estimate) while the tank is above it,
  so thrust is steady, then falls with the tank.
- **Choked nozzle equations** give the mass flow and thrust. Each nozzle is sized to give
  its configured force at the regulator's pressure at sea level. Below about 2.6 times the
  outside pressure the thrust is zero and the gas left stays in the tank.
- **Outside air thins with height** (U.S. Standard Atmosphere, 1976), which raises thrust a
  little and lowers drag. The ground is at sea level (our estimate), where this atmosphere's
  1.225 kg/m³ is 2 % denser than the constant model's 1.2.

It is slower. With 512 reported cars on an Apple M1 Pro, the C++ batch fell from 199,000 to
159,000 car control steps per second, and the training environment from 149,000 to 138,000
(medians of 5, each build with the constant model then the pressure model).

With the constant model, the default, the speed is as before. On the current car, medians
of 5 before this model was added (commit `906eca4`) and after: the C++ batch with 512 cars
172,000 and 171,000 car control steps per second, the training environment 146,000 and
143,000, and PD's 1,000 Stage A episodes 1.58 s and 1.54 s on MuJoCo. Each difference is
inside the spread between repeats.

The nozzles are fed at the tank's temperature (our estimate). Real nitrogen changes
temperature as a regulator throttles it, and this is ignored.

Not modelled: heat from the tank's walls (a real tank would hold more pressure and give
more), losses in pipes, the regulator's own behaviour (droop under flow, dip and overshoot),
flow separating from the walls of the nozzles when the tank is nearly empty, and the 200 L
and 400 L tanks as two.

### Can the reported figures all be true?

| Figure | With this model |
|---|---|
| 200 L and 400 L tanks, up to 10,000 psi, about 250 kg | Yes. 250 kg in 600 L is 417 kg/m³, about 7,100 psi at 20 °C, inside the rating. 600 L holds at most 297 kg. 250 kg does not fit in the 200 L tank, which holds 99 kg |
| Over 80 kN from four rear thrusters | Yes, as a burst: full thrust for 1.1 s, half by 1.4 s. It takes 128 kg of gas a second, through throats about 7 cm and exits about 14 cm across (our estimate's pressures) |
| 80 kN for longer | No. Cold nitrogen gives at most about 716 m/s (S10), so 250 kg holds 80 kN for 2.2 s at the very most |
| Corner and rear thrusters together, 160 kN | Only for 0.5 s at full, half by 0.7 s. No source says they can fire together |

### The two air models compared

From `results/air_model.json`: the reported car with a full tank, its nozzles held at full
high above the ground, and PD on Stage A, Realistic, seeds 0 to 999.

| | Constant | Pressure | Pressure is |
|---|---|---|---|
| 80 kN (lift or rear): full thrust | 1.73 s | 1.10 s | |
| half thrust | 1.89 s | 1.39 s | worse |
| total impulse | 150 kN·s | 116 kN·s | worse |
| 160 kN (lift and rear): full thrust | 0.82 s | 0.51 s | |
| half thrust | 0.96 s | 0.71 s | worse |
| total impulse | 150 kN·s | 117 kN·s | worse |
| PD success | 82.1 % | 81.6 % | worse |
| PD crashes | 17.9 % | 18.4 % | worse |
| PD gas per save | 70.0 kg | 74.5 kg | |

PD's difference is 5 seeds in 1,000, within noise: one rate near 82 % over 1,000 seeds has a
standard error of about 1.2 points. The file holds the thrust every 0.1 s. PD is not retuned: it plans with the car's mass
without gas, its predicted torques use the centre of mass without gas, and for the gas it
keeps for landing it assumes a fixed 600 m/s exhaust. It reads the thrust left from the tank gate, and its predictor runs the same model as the
simulator. A test replays a trace of that predictor in C++.

### Compared with NASA/TM-2012-217271

Hauser and Quinn, [Simulation of a Cold Gas Thruster System and Test Data
Correlation](https://ntrs.nasa.gov/citations/20120003741), February 2012, read on 1 January
2027 from [the Internet Archive's copy](https://archive.org/details/NASA_NTRS_Archive_20120003741).
It models a nitrogen roll-control system (four tanks at 3,600 psig holding 400 lb, a
regulator set to 600 psig, one valve and a 150 lbf nozzle) in the EASY5 fluid modeller and
compares it with a ground test.

| Part | The memo's model | This model |
|---|---|---|
| Tank | One supply volume | One volume, on nitrogen's constant-entropy curve |
| Regulator | A sprung poppet, stepped in time | Holds its pressure exactly and at once |
| Pipes | Gas momentum and losses at bends and fittings | None |
| Valve | A pilot-operated poppet, stepped in time | A 30 ms lag |
| Nozzle | Mass flow from the pressure and temperature upstream | The same, from the choked-flow equations |

What its test shows that this model leaves out, read from Figures 9 and 10 (approximate):

- **The regulator sags under flow.** 730 psia with the valve shut, about 510 to 560 psia
  while firing, after a dip to about 360 psia that takes about 0.3 s to recover. It rises to
  about 1,000 psia when the valve closes.
- **The nozzle gets less than the regulator gives**: about 430 to 460 psia, some 15 % less.
- **The dip can shut a pilot-operated valve** for a moment, which the test saw.

A constant loss changes nothing here, because each nozzle is sized to give its configured
force at the pressure it is fed. The rest makes this model optimistic: a real system would be
slower to reach full thrust, and its thrust would start to fall with more gas still in the
tank, so 1.1 s of full thrust is an upper figure. We have no figures for the car's regulator
or pipes, so neither is added. The memo's valve closes within 40 ms, the same order as our
30 ms lag.

The memo reports no thrust, mass flow or gas temperature, so the thrust and flow figures here
are still checked only against hand-worked values and published gas and air tables. Its own
model's chamber pressure while firing was about a quarter above the measured one.

## Not modelled

- With the constant air model: the gas' weight (the car weighs the same full as empty) and
  thrust falling as tank pressure falls. The thrust figure is held until the tank is nearly
  empty, so the car gets more from its gas at full force than a real one would.
- Rear-wheel drive: the simulator drives all four wheels.
- Fans, skirts, active wings and downforce.
- The hop and boost settings are the current car's, so with stronger nozzles Hop jumps
  much higher and Boost pushes five times as hard.

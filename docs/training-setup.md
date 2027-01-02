# Training setups

A training setup says what one run trains: the car, the world and how the policy learns. It is one short file that names what differs from the defaults.

```yaml
# configs/train/example.yaml
parts:
  ppo: refine
  reward: strict_heading
set:
  run.total_steps: 12_000_000
```

```bash
python -m ninelives.training_setup check configs/train/example.yaml   # refuse a wrong setup
python -m ninelives.training_setup show  configs/train/example.yaml   # every setting
python -m ninelives.training_setup diff  configs/train/base.yaml configs/train/example.yaml
python -m ninelives.train --config configs/train/example.yaml --run-id <name>
```

A setup with `parts` always trains on MuJoCo (`cpp/`, so it needs the C++ module, see `CONTRIBUTING.md`), so it may list any of the stages. It may hold two keys:

- `parts`: for each part, the preset to take. `current` changes nothing and every part has it.
- `set`: single values, by name.

A later value wins: `configs/train/base.yaml` (training) and `configs/*.toml` (the simulator), then the preset, then `set`, then `--set` on the command line. `parts: {}` is base on MuJoCo.

A file without `parts` names every value itself and trains as it always did.

## To change X, edit Y

| To change | Set (in `set:`, a preset or `--set`) | Preset that ships |
|---|---|---|
| the car | `car.name` (`current`, `reported`) | `car: reported` |
| drag, springs, engine, valves, nozzle force, save and crash rules | `car.<table>.<key>` of `vehicle.toml`, nozzles by name: `car.thrusters.nozzles.L_FL.max_force_n` | |
| the mode and its air tank | `air.mode`, `air.randomize_mode`, `air.realistic.<key>`, `air.arcade.<key>` | |
| the air model | `air.model` (`constant`, `pressure`; pressure needs `car.name: reported`), then `air.pressure_air.<key>` of `pressure_air.toml` | |
| the random air draws | `air.randomization.thrust_scale`, `.tank_capacity_kg`, `.unlimited_air_probability` | |
| the random tyre grip | `tyres.randomization.tyre_grip_factor`, `tyres.randomization.vary.tyre_grip` | |
| sensor noise | `sensors.randomization.noise.<key>`, `sensors.randomization.vary.sensor_noise` | |
| random cars | `random_car.randomize`, `random_car.randomize_share`, `random_car.randomization.<key>` | `random_car: none`, `half` |
| wind | `wind.randomization.wind_strength`, `wind.wind.storm.<key>` | |
| wind and shoves on every stage | `wind.outside_forces.strength` (0 to 1), `.wind`, `.shoves`, `.touchdown_lead_s` | `wind: half`, `full` |
| the flight stage's plate | `obstacles.stage_f.<key>`, `obstacles.widening.stage_f.<key>` | |
| stage G's obstacles, variations and conditions ([below](#scenarios-stage-g)) | `obstacles.<id>.enabled`, `.chance`, `obstacles.<id>.variations.<name>.enabled`, `.chance`, `obstacles.conditions.<name>.enabled`, `.chance`, `obstacles.generator.difficulty` | |
| the stages and their order | `stages.list`, `stages.weights.<stage>` | `stages: flight` |
| start states, success rules, the driver bot | `stages.stage_a.<key>`, `.stage_b`, `.stage_c`, `.stage_d`, `.stage_e`, `.stage_f`, `.episode`, `.widening`, `.driver_bot` | |
| the curriculum | `stages.curriculum.<key>`, `stages.curriculum_a.<key>` | |
| PD and the nozzle allocation | `controller.pd.<key>`, `controller.allocation.<key>` | `controller: legacy_allocation` |
| what the policy sees | `observation.clip_obs` | |
| the reward | `reward.weights.<name>`, `reward.shape.<name>`, `reward.survival_bonus` | `reward: strict_heading` |
| PPO | `ppo.<key>` | `ppo: refine` |
| steps, seed, checkpoints | `run.total_steps`, `run.seed`, `run.checkpoint.<key>` | |
| the share of episodes a simulator fault may end before training stops ([TRAINING.md](TRAINING.md#a-broken-car)) | `run.max_fault_share` | |

A key is the value's place in its file, so `show` lists every name there is.

Some values are shown but cannot be set, and the refusal says why: the car's shape, mass and nozzle places (they are in the URDF, which training does not rebuild), `pieces.json` and `approach.toml` (compiled into the simulator), what no training driver presses (Boost), the wind levels training does not draw from (`wind.off`, `wind.breeze`) and what MuJoCo does not have (residual control, the Hybrid controller, play moments).

A random reported car is drawn like the current one, and its tank is the same share of its own size as the current car's range is of the current tank.

`wind.outside_forces` is a world setting ([adr/004](adr/004-mujoco-simulator-in-cpp.md#outside-forces)): a training run's own evals fly with it too. Above strength 0 its wind replaces the one `wind.randomization` draws.

## Examples

Each one is compared with `parts: {}`. A test runs them (`python/tests/test_training_setup.py`).

### A reward weight

<!-- setup: reward-weight -->
```yaml
parts: {}
set:
  reward.weights.hard_landing: 0.0
```

<!-- diff: reward-weight -->
```text
reward.weights.hard_landing: 1.0 -> 0.0
```

### Random ranges

Every nozzle keeps its full force, and tyre grip is not drawn:

<!-- setup: random-ranges -->
```yaml
parts: {}
set:
  random_car.randomization.max_force_factor: [1.0, 1.0]
  tyres.randomization.vary.tyre_grip: false
```

<!-- diff: random-ranges -->
```text
random_car.randomization.max_force_factor: [0.85, 1.15] -> [1.0, 1.0]
tyres.randomization.vary.tyre_grip: true -> false
```

### PPO

<!-- setup: ppo -->
```yaml
parts:
  ppo: refine
```

<!-- diff: ppo -->
```text
ppo.learning_rate: 0.0003 -> 0.0001
```

### A new preset

A preset is a file `configs/parts/<part>/<name>.yaml` that holds only values of that part which differ from base. Here, `configs/parts/ppo/long_horizon.yaml`:

<!-- preset: ppo/long_horizon -->
```yaml
gamma: 0.995
```

<!-- setup: new-preset -->
```yaml
parts:
  ppo: long_horizon
```

<!-- diff: new-preset -->
```text
ppo.gamma: 0.99 -> 0.995
```

## Scenarios (stage G)

Stage G flies generated scenarios: one obstacle in one of its variations, plus whichever conditions came up (off-centre take-off, spinning take-off, low air, wind, shoves, stuck nozzle). The goal is to reach the finish, as on Stage D. It runs on MuJoCo only.

`configs/obstacles.toml` is the one list of them: each obstacle's id, name, text, variations, size ranges, chance, top speed and the card that added it. `obstacles.generator.difficulty` (0 to 1) widens the sizes, speeds and spins from each range's easy end towards its hard end. Every obstacle, variation and condition draws from its own random stream, so switching one off or changing its chance moves no size drawn for the others. A setup can switch and weigh them by name; the rest of the file is shown but changed only by editing it. A wrong name is refused with the closest right one.

```bash
python -m ninelives.train --config configs/train/scenarios.yaml --run-id <name>
python -m ninelives.eval --controller pd --stage G --simulator mujoco            # seeds from 20000000
python -m ninelives.eval ... --stage G --save-scenarios <folder>                 # keep each one as a file
python -m ninelives.eval --controller pd --simulator mujoco --scenarios <file or folder>
```

A report counts episodes and successes by obstacle and variation, and `obstacles_hash` is the fingerprint of `obstacles.toml` with the setup's changes (for saved files drawn with different settings, one fingerprint of all of theirs). Wind and shoves come from `obstacles.conditions`; `wind.outside_forces` and `wind.randomization` do not apply, and a strength above 0 is refused.

**Take-offs.** The off-centre and spinning take-offs shorten the run-up before the first piece (their `run_up_m`), so the car reaches it before the driver has steered back to the line or the spin has died.

**Top speeds.** Each is the last tested speed below the first failure when both cars are thrown at the generator's own shapes ([research/hard-hits.md](research/hard-hits.md#obstacle-top-speeds)), and no scenario starts or drives faster. Spin and wind were not tested. Plates and slippery patches have no solids; an obstacle made only of them takes the top of `scenarios.toml`'s `stage_f.speed_m_s`.

**Slippery ground.** `slippery_patch` and `split_grip_road` lay `slippery_patch` pieces ([SPEC §7.11](../SPEC.md)), which lower the friction of the tyres over them to the patch's `grip`. The driver's line runs straight over them; no scenario asks for a way round or a Hop. The 43 observations say nothing of grip, and the physical limit says `unknown`. The grip and patch sizes are a choice (`(start)` in `obstacles.toml`), not a measurement. Samples ([images/slippery-scenarios.png](images/slippery-scenarios.png)):

```bash
python -m ninelives.scenario_sheet --obstacles slippery_patch split_grip_road --out docs/images/slippery-scenarios.png
```

**Seeds.** Training uses 10000000 to 19999999 and validation 20000000 to 29999999. Higher seeds are kept for the exam and refused, as are lower ones. The trainer's 64-bit seeds are mapped into the training block. With stage G, `run.checkpoint.eval_seed` must put every eval seed of the run in the validation block, which `configs/train/scenarios.yaml` does.

### Impossible scenarios

Some scenarios no controller can save. Training, evals (checkpoint evals included) and `--record` leave out the ones the physical limit shows impossible: the plate gives more spin than the car can shed before it comes down, and the finish is too far to cross in the air (`nl_rules::scenario_verdict`; the limit is in [EXPERIMENTS.md](EXPERIMENTS.md), "Which bad starts can be saved"). The choice depends only on the seed and the settings, not on threads.

- **Training** flies the next training seed instead, wrapping inside the block, and logs the seeds it passed over. After 100 impossible seeds in a row it stops and names `obstacles.toml`.
- **An eval** flies no car for an impossible seed and draws no other, so it stays inside its seed range. The report lists them in `rejected_seeds`, and the summary is over the seeds flown. `--record` cannot name one.
- **A saved file** flies as written.

The limit holds only where a car rolls onto one flip or kick plate, is thrown up faster than the thruster interlock's `max_vertical_speed_m_s`, and then meets the finish: no wind, shoves, stuck nozzle or spinning take-off, and not the pressure air model. Every other scenario is `unknown` to it and is flown. **With the obstacles as committed it rejects none**: the strongest plate spins the car less than a touchdown is allowed to keep ([EXPERIMENTS.md](EXPERIMENTS.md), "Impossible stage G scenarios").

To count, per difficulty band, the share rejected and the save planner's label (savable, impossible or unknown, after its full search) for the rest:

```bash
python -m ninelives.scenario_count --first-seed <seed> --count <seeds per band>
python -m ninelives.scenario_count ... --car reported
```

The bands are `[count] difficulty_bands` of `configs/save_planner.toml`, each a value of `generator.difficulty`, and every band draws the same seeds. One run takes at most 200 scenarios over all bands. It writes `results/save_planner/scenario_count_<mode>_<first seed>.json` (`..._<mode>_<car>_<first seed>.json` for another car), and `.partial` beside it while it runs. Here `impossible` is ruled out from the state the car flew to, after the plate, which is tighter than the bounds used before flying. `unknown_parts` splits each band's unknown scenarios into those the limit does not hold for and those it holds for with no landing found, which is not proof that none exists.

### Scoring PD and drawing the scenarios

```bash
python -m ninelives.scenario_report   # results/generated_scenarios.json
python -m ninelives.scenario_sheet    # docs/images/generated-scenarios.png (needs OpenGL)
```

The report takes the count of the reported car from seed 20600000 (`--counts` names another; `--car` and `--mode` must match it) and refuses one made on another simulator or other obstacle settings, so count again after changing `obstacles.toml`. PD flies every band on the validation seeds 20610000 to 20619999 (`--first-seed` and `--count` stay inside them). Each variation that is switched off is listed with what [the hits](research/hard-hits.md#obstacle-top-speeds) measured of it and PD's success with only it switched on. The sheet has one row per obstacle and one column per band.

### The scenario file

A saved scenario is one JSON file that flies again without the generator and after `obstacles.toml` changes. `--scenarios` takes one file or a folder; the files of a folder share a car and a mode, and each has its own seed. A file can be written by hand (`python/tests/data/scenario_by_hand.json`); a bad field is refused by name. The course needs a `finish`, `start.position_m` must be inside `course.bounds`, and `start.air_kg` may be at most `car_values.tank_capacity_kg`.

| Field | Holds |
|---|---|
| `version`, `units` | 1, and the units of every number (they may not be changed) |
| `car`, `mode` | `current` or `reported`; `realistic` or `arcade` |
| `seed` | what the gusts, sensor noise and driver wobble come from |
| `obstacle`, `variation`, `conditions`, `difficulty`, `settings_hash` | labels: they name the scenario in reports and change nothing in the flight |
| `course` | a course file ([SPEC §7.11](../SPEC.md)) |
| `start` | position, rotation, velocity, spin and air in the tank |
| `driver` | the line of ground points the driver bot follows and its speed |
| `time_limit_s` | up to 600 |
| `car_values` | the drawn car: mass, inertia, nozzle forces, tyres, ground, delay, noise, tank and stuck nozzle |
| `wind`, `shoves` | the wind in m/s, and each shove ([below](#shoves-and-the-air-model)) |

#### Shoves and the air model

A shove is `trigger` (`at_step`, `in_flip_tilt_rad` or `before_touchdown_s`), `point_m` (where it lands, body frame, from the frame's origin), `impulse_n_s` (body frame, before any shrinking) and `angular_limit_n_m_s` (zero or more). The moment is worked out when the shove lands, about the centre of mass the car has then. If it is larger than the limit, the whole push shrinks to it.

The air model is not part of the file. `--air` (or a setup's `air.model`) chooses it for the run, so a file saved under `--air pressure` and flown without it flies the constant model. A report names the air model it flew as `air`; without `air` it flew the constant one. With pressure air the centre of mass moves with the gas, so the same shove twists the car by a different amount.

### Adding a variation or an obstacle

Both are edits to `configs/obstacles.toml` alone: the generator, the setup names and the reports pick them up. A piece's `kind` is `ramp`, `kicker`, `flip_plate`, `kick_plate`, `halfpipe`, `table_top` or `slippery_patch` (`length_m`, `width_m` and `grip`, the tyres' friction coefficient on it; with a `side` it keeps to that side of the driver's line, and without one it is centred), and a new kind of piece needs code. The file is checked when it is read. A test adds each example below and flies it (`python/tests/test_scenarios.py`).

A change to an obstacle's sizes or pieces changes its shapes, so `cargo test -p nl-rules` fails until both cars have been thrown at them again ([the commands](research/hard-hits.md#obstacle-top-speeds)) and the top speeds match.

A new variation of the ramp, two at the steepest tested angle:

<!-- obstacles: add-variation -->
```toml
[ramp.variations.steep_two]
name = "Two steep ramps"
enabled = true
chance = 1.0
pieces = [
    { kind = "ramp", sizes = { angle_deg = [8.0, 8.0] } },
    { kind = "ramp", gap_m = [60.0, 40.0], sizes = { angle_deg = [8.0, 8.0] } },
]
```

A new obstacle needs its own table and at least one variation. `sizes` are `[easy, hard]`; take them from something tested. Until its own shapes have been thrown at, mark the top speed provisional and say in `top_speed_source` where it came from:

<!-- obstacles: add-obstacle -->
```toml
[low_wall]
name = "Low wall"
text = "A low wall with a ramp up to its top."
enabled = true
chance = 1.0
top_speed_m_s = 20.0
top_speed_provisional = true
top_speed_source = "docs/research/hard-hits.md: not thrown at itself; the nearest shape, the flat table top, passes at 20 m/s"
card = "the card that adds it"
run_out_m = 60.0
sizes = { height_m = [0.8, 1.0] }

[low_wall.variations.single]
name = "Single"
enabled = true
chance = 1.0
pieces = [{ kind = "table_top" }]
```

## `--set`

`train` takes `--set name=value` as often as needed, on a setup with parts or a file without. The value is read as YAML. A file without `parts` takes its own `section.key` names (`ppo.gamma`, `checkpoint.every_steps`, `reward_overrides.hard_landing`) and the part names that mean the same; a value that lives in a TOML file needs a setup with parts. A setup with parts takes both kinds of name too.

`run_trial` takes one `--set` per trial and refuses a world setting.

## World and learning

A setting is **world** when it changes what an eval episode is: the car, the physics, the start ranges, the success rules, the stage list, PD's gains. It is **learning** when it only changes training: PPO, the reward, the curriculum, the random draws, the noise. `show` marks each one (the table is `python/ninelives/setup_parts.py`).

There is no freeze yet. Once `configs/freeze.json` exists, `show` marks world settings `locked` and a setup with parts that changes one, the car included, is refused. A value no setup with parts can set is marked `fixed`; the others are `free`.

## Saved settings

Every run writes `runs/<id>/settings.yaml`: every final setting, the car, the simulator's texts, the URDF and their hash. This starts the same run again, whatever base.yaml, the presets or the TOML files say by then:

```bash
python -m ninelives.train --config runs/<id>/settings.yaml --run-id <new-id>
```

It reuses `--init-from` and `--keep-curriculum`, and is refused if the checkpoint, the play moments file or `approach.toml` has changed since, or if the file was edited (its hash no longer matches). The same code and machine are needed for the same policy, bit for bit. `--set` cannot change a saved file; `--total-steps` still applies and is saved into the new run. `--resume` never rewrites the file: it warns and names the settings that now differ.

`run_trial` saves the same file once per hash in `trial_settings/` beside its log, and each record holds the hash. A changed preset or TOML value changes the hash, so the old baseline no longer matches. Baselines logged before setups had a hash do not match either: run `--baseline` again. A new setting changes every hash too: a `settings.yaml` or baseline made before `run.max_fault_share` existed no longer matches, so start from the setup file instead.

## Old files, checked once

On 2026-12-31, on the development Mac, all 18 files then in `configs/train` were run through the code at commit `7af1c77` and through the code that added setups. Each was shortened the same way (4 cars, 512 steps, 2 eval episodes). Settings, every simulator config text sent, curriculum progress and policy weights were identical for all 18. The lasting test (`python/tests/test_training_setup.py`) reads the files and TOML texts of the day, so later edits to them do not break it.

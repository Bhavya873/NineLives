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

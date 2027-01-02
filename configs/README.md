# Configs

Tunable numbers live here, not in code (CONTRIBUTING.md, golden rule 6).

| File | Arrives in | Holds |
|---|---|---|
| `vehicle.toml` | M1 | chassis, wheels, suspension, drive |
| `car_model.toml` | after v1 | wheel and hub mass and size, for the URDF only |
| `modes.toml` | M3 | Realistic and Arcade parameters |
| `vehicle_reported.toml`, `modes_reported.toml` | after v1 | the second car, `--car reported` (`docs/reported-car.md`) |
| `pressure_air.toml` | after v1 | the reported car's second air model, `--air pressure`: tank, nozzles, atmosphere and nitrogen's curve, each sourced |
| `controllers.toml` | M4 | PD gains, thruster allocation weights |
| `scenarios.toml` | M4 | training stage spawn ranges (A–E), driver bot, domain randomization |
| `pieces.json` | M7 | procedural course pieces and their safe ranges (Stage D) |
| `obstacles.toml` | scenarios | stage G's obstacles, variations and conditions: sizes, chances and top speeds (`docs/training-setup.md`) |
| `save_planner.toml` | run analysis | the save planner's search and samples, and the difficulty bands stage G scenarios are counted at (`docs/training-setup.md`) |
| `reward.toml` | M5 | reward weights |
| `approach.toml` | G2 | when an entry onto a piece counts as clean and when a body touch is a Scrape (`docs/contracts/traversal.md`, `crash-scrape.md`) |
| `failure_rules.toml` | run analysis | the five rules that name the likely causes of a failed run, and their limits (`docs/run-analysis.md`) |
| `clean_landing.toml` | run analysis | the limits a landing must keep to count as clean, borrowed by file and key, and the proposed settle time (`docs/TECHNICAL.md` §8) |
| `run_storage.toml` | run tables | where recorded runs and their tables are kept, and the space limit |
| `play.toml` | play moments | the limits a play moment must pass (`docs/contracts/play-moments.md`) |
| `train/*.yaml` | M5 | training setups, one per run (see below) |
| `parts/<part>/*.yaml` | setups | presets a setup names: only what differs from `base.yaml` and the TOML files (`docs/training-setup.md`) |

## Training runs (`train/`)

- `base.yaml`: the default settings. It names every value, and a setup made of parts starts from it.
- `example.yaml`: a setup made of parts, on MuJoCo.
- `scenarios.yaml`: trains on the generated scenarios of `obstacles.toml` (stage G).
- `whole-chain.yaml`: the tiny run of `python -m ninelives.whole_chain`, which only tests the tools and is not logged.
- `flight-r5.yaml`: the run behind the shipped `models/policy.json` and the viewer checkpoints (the R4 policy retrained on the widened draws, 60M-step best checkpoint). `flight-r6.yaml` is the rejected retry (DECISIONS 2026-11-09). `flight-r4.yaml` is the run before, and `flight.yaml`, `flight-r3.yaml`, `flight-r3b.yaml` are its earlier rounds.
- `residual.yaml`, `residual-r1.yaml`, `residual-r2.yaml`: the residual (PD plus AI nudge) rounds from before the flight stage.
- `hover-broken.yaml`, `hover-fixed.yaml`: the two runs of the hover-hack experiment.

Each run is logged in `docs/EXPERIMENTS.md`.

Other folders: `courses/` holds course JSON (`playground.json` is the game world, `arena.json` the viewer's obstacle arena, `bumps-strip.json` a test strip, `gauntlet.json` the retired demo course kept for sim tests). `models/policy.json` is the shipped policy.

# docs

Start with `../SPEC.md` (what to build) and `DECISIONS.md` (why it changed). Everything else is below.

## Core
- `DECISIONS.md`: one row per decision, newest at the bottom. A change to the golden trace needs a row here.
- `EXPERIMENTS.md`: every training run and eval round, with the config, seed and result files in `../results/`.
- `TECHNICAL.md`: how the system is built and where the code lives.
- `control-link.md`: the messages between the simulator and a control program, byte by byte. A test reads its tables.
- `reported-car.md`: the second car, from published figures: every value, its source and confidence, and which figures cannot all be true.
- `ideas.md`: one record per idea, from prediction to decision, in five steps; the records are in `ideas/`.
- `recording.md`: eval runs recorded as MCAP files: topics, commands, versioning and cost.
- `run-analysis.md`: recorded runs as Parquet tables, the SQL over them, what each run is measured for, the rules that name likely causes of failure, and the space they take.
- `landing-examples.md`: the clean landing limits and the 24 staged endings, each with its verdicts and a picture. Made by `python python/tests/landing_examples.py`.
- `training-setup.md`: one short file per training setup: parts, presets, `--set` and saved settings.
- `TRAINING.md`: how to train, resume and inspect a policy on your own machine.
- `AI-IN-PLAIN-WORDS.md`: the training pipeline explained without jargon.

## Contracts (`contracts/`)
Rules frozen before the stunts/speed/viewer work. Code comments point at them.
- `play-moments.md`: crashes players share, and how training uses them.
- `survival.md`: a clean entry never crashes up to 200 km/h. `traversal.md`, `crash-scrape.md`, `ramp-curvature.md`: how pieces are entered, scraped and shaped.
- `stunt-states.md`: planned stunt states. `g-meter.md`: peak g per stunt. `events-hud.md`: event and HUD fields.

## Decisions with long reasons (`adr/`)
- `001-one-deterministic-physics-core.md`, `002-pyo3-batched-sim.md`, `003-resumable-chunked-training.md`, `004-mujoco-simulator-in-cpp.md`, `005-browser-game-on-mujoco.md` (a plan, not built), `006-rules-without-a-physics-engine.md`.

## Research (`research/`)
- `hard-hits.md`: whether the MuJoCo car bounces off obstacles, the contact settings chosen and the speeds that can be trusted.
- `cpp-tracks.md`: a measurement from 2026-12-30 of how MuJoCo drove the game's ramps, drops and fast cars, against Rapier.
- `training-profile.md`: the three largest costs in a training round.
- `speed-survival.md`: drive values and what makes a car crash at speed.
- `stunt-planning.md`: planned flips and measured air budgets.
- `control-upgrade-audit.md`: what the thruster controller sees and drives, before the control upgrade.

## History (finished, kept for the record)
- `BUILD-PLAN.md`: the original M0 to M8 build plan. The Gauntlet in it is retired.
- `plans/2026-10-27-stunts-speed-viewer.md`: the plan behind the contracts.
- `plans/cpp-migration.md`: the plan to move the game to C++. Its track tests failed; its verdict was replaced on 2026-12-30 (`adr/004-mujoco-simulator-in-cpp.md`).
- `plans/tracked-runs.md`: six tracked training runs, never started. Replaced by MuJoCo training; do not run.

## Images (`images/`)
Only images the README, SPEC, a doc or a script uses: `game.png`, `viewer.png`, `viewer-curve.svg`, `results-by-stage.svg`, `hover-hack.svg`, `generated-scenarios.png` (`python -m ninelives.scenario_sheet`, in `EXPERIMENTS.md`), and `landing-examples/` for `landing-examples.md`.

# results

Every number in the README, SPEC and docs comes from a file here. Files are never edited by hand: a rerun overwrites them and git shows the change. Rust and Python write to these exact paths and the web tests read some of them, so the top-level names are fixed.

## Current eval files (top level)

Name pattern: `eval_<controller>_<stage>_<mode>.json` (+ `.csv` from the Python eval). 1000 episodes each. A `_dr` suffix means domain randomization was on.

- `eval_off_*`: no controller (Stages A and B). Cited by README and docs/EXPERIMENTS.md.
- `eval_pd_*`: the PD controller, Stages A to E, both modes (`_dr` for Stage A realistic). Cited by README, docs/EXPERIMENTS.md.
- `eval_hybrid_*`: PD plus the trained AI (r5, `policy_hash` 5c325d425e7b3f90), Stages A to E, both modes. Cited by README, docs/EXPERIMENTS.md.
- `eval_ai_*`: the AI alone on Stage A (arcade, realistic, realistic `_dr`). `eval_ai_A_realistic.json` (+ `.csv`) is read by `web/tests-node/policy.test.mjs` (wasm must match native) and was rerun with the r5 policy; the other `eval_ai_*` and the Hybrid files under `widening_2026-11/` (except `widened/eval_hybrid_A_realistic.json`) were made with the previous policy (R4, `policy_hash` 40d054618d409972) and are not regenerated. All ten `eval_hybrid_*` files were regenerated on 2026-11-10 with the shipped r5 policy (`policy_hash` 5c325d425e7b3f90, seeds 0 to 999, same physics and controller config hashes as the `eval_pd_*` files). The shipped policy's numbers on the widened draws are in `flight-r5_2026-11/`.
- `crowd_view_frame_time.json`: frame times of the 256-car crowd view (`crowd.html`) in a shown Chromium window at phone and laptop window sizes, from `web/scripts/measure-crowd-frame.mjs`.
- `game_frame_time.json`: frame times of the game driving in the playground before (`old`) and after (`new`) the daylight look, on the same machine, window and pixel ratio, with the frame limit and verdict, from `web/scripts/measure-game-frame.mjs`.
- `mujoco_browser.json`: MuJoCo in the browser: load time, download size, wasm memory, `mj_step` speed for 1, 8 and 64 cars and frame time, at full speed and with a 4x CPU slowdown, from `web/scripts/measure-mujoco-browser.mjs` (docs/TECHNICAL.md §9.1).
- `physics_fingerprint/`: the physics fingerprint on the 8-core Mac (CONTRIBUTING.md). `before.json`, `after_rename.json`, `cpp_change.json` and `rust_change.json` are what `python -m ninelives.physics_fingerprint --save` wrote around temporary edits that were then reverted, both modules rebuilt each time: renaming a C++ and a Rust variable and adding a comment gave `same`; air drag made 2% stronger in `cpp/src/simulator.cpp` changed all 22 flights; Boost made 2% weaker in `crates/nl-sim/src/hop_boost.rs` changed `boost` only. `eval_time.json`: seven PD evals of 1,000 episodes with and without the fingerprint, taking turns in fresh processes.
- `mirror_test.json`: 1,000 mirrored pairs on MuJoCo (seeds 28,610,000 to 28,610,999): the half-step tolerance, the gap between a car and its mirror twin in the air and with PD, and PD's and the shipped AI's landing rates with paired 95% intervals, from `python -m ninelives.measure_mirror` (docs/TECHNICAL.md §8.2).
- `practice_gain.json`: whether practising a player's crashes gives a real gain (SPEC 9.14): five players at 5, 10, 20 and 50 crashes and three search methods, each scored on 500 crashes no player practised and on 1,000 ordinary Stage A and F starts, from `cargo run --release -p nl-practice --example practice_gain`. It does not, so practice is not in the game (docs/EXPERIMENTS.md).
- `reported_car.json`: the reported car beside the current one (thrust to weight, burn times, PD on Stage A in MuJoCo, seeds 0 to 999), from `python -m ninelives.measure_reported_car` (docs/reported-car.md).
- `mujoco/eval_{pd,hybrid}_A_realistic.json` (+ `.csv`): PD and the shipped Hybrid on Stage A in MuJoCo, seeds 0 to 999, from `python -m ninelives.eval --simulator mujoco` (docs/adr/004).
- `mujoco/eval_{pd,hybrid}_F_realistic.json` (+ `.csv`): PD and the shipped Hybrid on Stage F in MuJoCo, seeds 1,500,000 to 1,500,999 (docs/adr/004).
- `mujoco/eval_{pd,hybrid}_D_realistic.json` (+ `.csv`): PD and the shipped Hybrid on Stage D in MuJoCo, seeds 1,500,000 to 1,500,999, on courses without the pieces docs/research/hard-hits.md leaves out (docs/adr/004).
- `mujoco/all_stages/eval_{pd,hybrid}_{A..F}_realistic.json` (+ `.csv`) and `eval_{pd,hybrid}_C_arcade`: PD and the shipped Hybrid on every stage in MuJoCo, seeds 1,500,000 to 1,500,999. Arcade Stage C is there because Realistic draws no car row (docs/adr/004).
- `flight_check/macos.json`: the baseline of `python -m ninelives.flight_check`: PD and the shipped AI on Stage A in MuJoCo, seeds 0 to 999, with each seed's outcome (CONTRIBUTING.md).
- `mujoco_stage_d_speed.json`: MuJoCo training speed on Stage A before Stage D and after, and on Stages D and F, at 64 and 512 cars, and the time to reset a car before and after, from `python -m ninelives.measure_course_speed --before <PYTHONPATH of the earlier build>`.
- `mujoco_course_speed.json`: MuJoCo training speed on Stage A before courses and after, and on Stage F, at 64 and 512 cars, and the time to reset a car on flat ground, on Stage F and on a course with a ramp and a box, as that script measured them on 2026-12-31 before Stage D.
- `hard_hits.json`: the car thrown at slopes, a kicker, walls, an edge and a lip at 5 to 100 m/s, under the contact settings from before and each fix tried: peak force, overlap, energy gained, rebound and pass or fail for every hit, and the shipped settings on the course pieces, from `build/cpp/hard_hits .` (docs/research/hard-hits.md).
- `robustness_sweep.json`: success of PD, the shipped AI and the Hybrid on Stages A and B in MuJoCo as one thing changes (control delay, mass, tyre grip, one stuck nozzle), 1,000 episodes per point from seed 1,600,000, and where each starts to fail, from `python -m ninelives.robustness_sweep` with `configs/robustness.toml` (docs/EXPERIMENTS.md).
- `outside_forces.json`: success and crash rates of PD and the shipped Hybrid on Stages A to F in MuJoCo at outside-force strengths 0 to 1, with wind only, shoves only and both, 1,000 episodes per point from seed 28,100,000, from `python -m ninelives.outside_force_sweep` with `configs/outside_force_sweep.toml`; drawn in `docs/images/outside-forces.svg` (docs/EXPERIMENTS.md).
- `save_planner/`: which bad starts can be saved (`python -m ninelives.save_planner`, `configs/save_planner.toml`): `tries.json` (landings against tries for both searches on 20 starts, drawn in `docs/images/save-planner-tries.svg`), `tuning/` (the same run with other search settings, each file holding its settings), `comparison.json` (the two searches on the next 100 starts) and one label file per sample, with the label, who landed it and the search's knots for every start (docs/EXPERIMENTS.md).
- `mujoco_batch_speed.json`: car control steps per second at 1, 64 and 512 cars, three repeats each, for the C++ batch alone, the MuJoCo training environment, `mujoco.batch` from Python (`mj_step` only, so not like for like) and the Rust environment, from `python -m ninelives.measure_mujoco_batch`.
- `recording_speed.json`: PD evals of 1,000 runs on MuJoCo with recording off and `--record all`, on Stage A before and after random cars and courses were recorded and on Stage F with random cars: time, size per run, peak memory, how often the simulator waited, commit and load, from `python -m ninelives.measure_recording --before <PYTHONPATH>` (docs/recording.md). Recording misses its 5% goal.
- `run_tables.json`: 1,000 recorded Stage A runs searched three ways (the MCAP files, Parquet tables with every step, and with summaries plus the failed runs' steps): size, build time and three questions, 5 repeats each, from `python -m ninelives.measure_run_tables` (docs/run-analysis.md).
- `failure_causes.json`: the likely causes of the failed runs of PD and the shipped Hybrid with the reported car on MuJoCo, Stages A and F, seeds 28,400,000 to 28,400,999: success rate, rare situations, the failed and successful runs each rule matches, every failed run with its margins, and how each margin agrees with an independent verdict, from `python -m ninelives.measure_failure_causes` (docs/run-analysis.md).
- `planted_faults.json`: on the same seeds and car, a lift nozzle stuck shut and a car turned 90 degrees before landing: how many the run measures named, misnamed and missed, and what they claim of runs with no fault, from `python -m ninelives.planted_faults` (docs/run-analysis.md).
- `mujoco_batch_speed_1_thread.json`: the same at 64 and 512 cars on one thread (`--cars 64 512 --threads 1`).
- `onnx_parity.json`: the ONNX form of `models/policy.json` against the Rust forward pass on 10,000 observations (action differences and ONNX Runtime time per batch), from `python -m ninelives.onnx_parity` (docs/TRAINING.md).
- `training_speed.json`: training steps per second, peak memory and machine details for each number of cars, from `python -m ninelives.measure_speed` (docs/TRAINING.md).
- `training_speed_take_rows.json`: `measure_speed` before (`f1bcdc6`) and after (`ed43a29`) copying the update's minibatch rows in Rust, from `measure_speed --before`. At 4,096 cars the median update went from 44.87 s to 42.73 s and median steps per second from 38,618 to 40,423 (docs/research/training-profile.md).
- `cars_by_score.json`: success on Stage A after 2 minutes of training with 64, 512 and 4,096 cars, three seeds each, and the number of cars chosen from it, from `python -m ninelives.compare_cars` (docs/TRAINING.md).
- `trials.jsonl`: one record per training experiment, appended by `python -m ninelives.run_trial` (docs/TRAINING.md). Unlike the other files, a rerun adds a line.
- `update_speed.json`: the PPO update's time and steps per second with torch's default thread count and others, from `python -m ninelives.measure_update` (docs/TRAINING.md).
- `tracked_runs_speed.json`: training speed with `configs/train/tracked-base.yaml` at 64 cars, on a busy machine, which the times in docs/plans/tracked-runs.md are worked out from.
- `training_speed_split.json`: the same measurement before (`ba5f144`) and after (`177eced`) splitting the cars over the performance cores, from `measure_speed --before`. Median steps per second went from 32,227 to 31,740 at 64 cars, 39,264 to 38,797 at 1,024 and 39,795 to 39,117 at 4,096: no gain.
- `training_profile.json` / `.prof`: where one training round's time goes, and the profile it was computed from, from `python -m ninelives.profile_round` (docs/research/training-profile.md).
- `hover_hack.json`: the hover-hack experiment (SPEC 9.11, docs/TRAINING.md, README chart `docs/images/hover-hack.svg`).
- `stunt_budget.json`: air budget per stunt (docs/research/stunt-planning.md, docs/EXPERIMENTS.md).
- `speed_sweep_after_pieces.json` / `.csv`: speed sweep over all piece kinds; named in the `nl-control` survival test.
- `speed_sweep_after_floor_hook.json` / `.csv`: the same sweep after the floor contact fix, 0 crashes (docs/contracts/survival.md, docs/EXPERIMENTS.md).
- `viewer_landing_rates_after_floor_hook.json`: viewer landing rates after the floor contact fix (docs/EXPERIMENTS.md).

## Folders

- `baseline_2026-10/`: PD and Hybrid on Stages A to F, plain and randomized, under the physics before the stunts/speed/viewer work. Has its own `README.md`. Cited by SPEC (viewer rates), docs/EXPERIMENTS.md, docs/TECHNICAL.md, docs/research/speed-survival.md.
- `flight-r5_2026-11/`: the r5 promotion (DECISIONS 2026-11-09): compact per-cell Hybrid and PD results for the old policy, r5 and the rejected r6 on three seed blocks (widened and legacy draws), the viewer landing rates of the `flight-r5` checkpoints, `check_gate.py` (recomputes the promotion rule) and `gate.txt`. Has its own `README.md`. Cited by README, docs/EXPERIMENTS.md.
- `control_upgrade/`: the PD control upgrade experiments (docs/control-upgrade-audit.md, docs/EXPERIMENTS.md). Each folder has a `manifest.json` (settings, hashes, per-cell numbers).
  - `2026-10-26-legacy-pd/`: the legacy PD baseline, A to F.
  - `2026-10-26-pd-model-fix/`: the actuator-aware PD fix (manifest only).
  - `2026-10-27-pd-cma-tune/`: the CMA-ES retune that was not adopted (manifest, tuning log, validation summary).
  - `2026-10-27-gate-tilt/`, `2026-10-27-r3/`, `2026-10-27-r4/`: manifest and validation summary for the hand-over tilt test and training rounds R3 and R4.

## Removed in the repo cleanup

`widening_2026-11/before/` and `widening_2026-11/widened/`: PD and Hybrid (the policy of `models/policy.json`), Stages A and F, both modes, 1000 episodes, seed 0, made with the old draws (`--legacy`) and with scenarios.toml `[widening]`. Rows carry `preset`, `strength` and `spin_axis`; each file has `by_preset` and `by_axis` tables. Tables are in docs/EXPERIMENTS.md. `widened/eval_hybrid_A_realistic.json` is read by `web/tests-node/crowd.test.mjs` and was rerun with the r5 policy.

Raw per-candidate eval files under `control_upgrade/*/candidates/` and `control_upgrade/2026-10-26-pd-model-fix/hybrid_r2_latest/` (their numbers stay in the manifests), and the superseded speed sweeps `speed_sweep_after_drive`, `speed_sweep_after_merge` and `speed_sweep_drive_candidate` (their numbers stay in docs/EXPERIMENTS.md and docs/research/speed-survival.md). 66 files, about 12 MB.

The SVG charts in `docs/images/` are drawn from these files by `python -m ninelives.charts` (the old `report_charts` module was merged into it).

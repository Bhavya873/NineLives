# Nine Lives

A browser game where an AI fires a car's 10 cold-gas thrusters so it lands on its wheels, plus its training tools. Physics is moving from Rapier (Rust) to MuJoCo (C++): `docs/adr/004-mujoco-simulator-in-cpp.md`.

Backticked paths start at the root or their line's first folder; `python/tests/test_project_map.py` checks them.

## Map

Rust (`crates/`):
- `crates/nl-rules/src/`: rules without a physics engine: `car_state.rs`, `thrusters.rs`, `tank.rs`, `events.rs`, `obs.rs` (43 values), `reward.rs`, `course*.rs`, `scenario*.rs`, `modes.rs`
- `crates/nl-sim/src/`: the Rapier car and what flies it: `world.rs` (step), `world/external.rs` (cars MuJoCo moves), `car.rs`, `episode.rs`, `training.rs`, `eval.rs`. Rule tests: `crates/nl-sim/tests/`
- `crates/nl-control/src/`: `pd.rs`, `ai.rs`, `hybrid.rs`, `allocation.rs`, `stunt.rs`, `link/` (messages to a control program, `docs/control-link.md`)
- `crates/nl-policy/`: runs `models/policy.json`
- `crates/nl-practice/`: practice on crashes (not in the game)
- `crates/nl-moments/`: sharing server (`deploy/`)
- `crates/nl-py/src/`: Python module ninelives_sim: `batched_sim.rs`, `mujoco_episodes.rs`
- `crates/nl-wasm/src/`: browser API: `lib.rs`, `crowd.rs`

Dependencies: rules <- policy <- control <- sim <- practice, moments, py, wasm.

C++ (links no Rust; repeats some nl-rules rules):
- `cpp/`: `src/simulator.cpp` (step), `src/actuators.cpp`, `src/car_model.cpp`, `src/batch.cpp`, `src/recorder.cpp`, `include/ninelives/`, `python/module.cpp` (module ninelives_mujoco), `tests/`, `hard_hits/` (obstacle throws), `proto/` (recording messages)

Python:
- `python/ninelives/`: `train.py`, `env.py`, `mujoco_batch.py`, `setup_parts.py` (every training setting), `sim_config.py`, `eval.py`, `export.py`, `recording.py`
- `python/tests/`, and `python/typings/` (stubs for both modules: update with their API)

Web:
- `web/`: `src/game/main.ts`, `src/viewer/main.ts`, `src/viewer/grid-main.ts` (crowd), `src/runs/main.ts`, `src/render/`, `src/ui/`, `src/wasm-bridge/`, `src/shared/`, `src/sharing/`, `tests-node/`, `tests/` (Playwright), `bench/` (MuJoCo in the browser)
- `web/scripts/`: build and measure

The rest:
- `configs/`: tunable numbers (`configs/README.md`), `train/*.yaml` setups, `parts/` presets
- `courses/` (course JSON), `models/` (shipped policy), `assets/car/` (URDF, model)
- `results/` (committed evals and measurements), `sql/` (queries over recorded runs), `deploy/` (sharing server, nginx)
- `scripts/`: `check.sh` (the checks, and which paths break which), `install.sh` (new venv)
- `.github/`: CI, running `scripts/check.sh` steps

## Checks (from the root)

Per shell:

```bash
export NINELIVES_VENV="${NINELIVES_VENV:-$PWD/.venv}"
V="$NINELIVES_VENV"
export PYTHONPATH="$PWD/target/pymod/mod:$PWD/build/cpp/python:$PWD/python"
```

Never pip install or maturin develop into the venv: it may be shared. Its ninelives_sim may be old, and is used silently without target/pymod on PYTHONPATH. Web needs Node 22.18+ and wasm-bindgen (`web/scripts/build-wasm.mjs`).

```bash
# Rust: one test file, then lint
cargo test -p nl-sim --locked --test tank_and_hop
cargo clippy -p nl-sim --all-targets --locked -- -D warnings && cargo fmt --all --check
# Build both modules
scripts/check.sh --step python-module
scripts/check.sh --step cpp-build
# Python
NINELIVES_REQUIRE_MODULES=1 "$V/bin/pytest" python/tests/test_env.py -q
scripts/check.sh --step python-ruff
scripts/check.sh --step python-types
# C++: one test
cmake --build build/cpp --target test_physics && ctest --test-dir build/cpp -R '^physics$' --output-on-failure
# Web (npm ci: once, and after lockfile changes)
(cd web && npm ci)
(cd web && npm run wasm && node --test tests-node/keyboard.test.mjs && npm run lint && npm run build)
# Browser test: after the build and npx playwright install chromium; free port
(cd web && PLAYWRIGHT_PREVIEW_PORT=4311 npx playwright test tests/hud.spec.ts)
```

## After a change

| Changed | Redo |
|---|---|
| nl-rules, nl-sim, nl-control, nl-policy | the python-module step and `(cd web && npm run wasm)` |
| nl-py / nl-wasm | only the python-module step / only `npm run wasm` |
| `cpp/` | `scripts/check.sh --step cpp-build`, then `ctest --test-dir build/cpp` |
| A file in `configs/` or `courses/` (many are compiled into crates) | as for nl-rules; for configs also the C++ build and tests |
| A rule both simulators have | change both; if a trace test fails on purpose, `UPDATE_ACTUATOR_TRACE=1 cargo test -p nl-sim --test actuator_trace` or `UPDATE_PRESSURE_TRACE=1 cargo test -p nl-sim --lib pressure_trace` |
| `configs/vehicle*.toml`, `configs/car_model.toml` | `"$V/bin/python" -m ninelives.car_urdf`, and again with `--car reported` |
| Physics | fingerprint before and after (`CONTRIBUTING.md`, "Checking that the physics did not move") |
| A file format | `"$V/bin/pytest" python/tests/test_whole_chain.py` |

## Do not edit by hand

- Generated: `assets/car/*.urdf`, `cpp/tests/data/nlsim_*.csv`, `web/public/` except `crowd/progress.json`, web/src/wasm, `docs/images/*.svg`, `python/.basedpyright/baseline.json`, the data in `results/`
- Third-party: `assets/car/model/`, `cpp/proto/foxglove/`
- Change only on purpose, saying why: `models/policy.json`, `crates/nl-sim/tests/golden/` (add a row to `docs/DECISIONS.md`), `results/flight_check/`

## Docs

`SPEC.md` (§7 simulation, §9 training, §11 web), `docs/TECHNICAL.md` (how it works), `CONTRIBUTING.md` ("Commands", "Checking before you push", "Style"), `README.md` ("Set up"), `docs/README.md` (docs index).

## Rules

- Physics, observations and rewards live in nl-sim and nl-rules, copied only in `cpp/`. Never in Python or TypeScript.
- Same seed, same result: seeded ChaCha8Rng, no clock or unordered iteration. Exam seeds never reach training.
- New force, torque or frame: write the sign test first. Tunable numbers go in `configs/`.
- Never weaken a test, limit or baseline to pass.
- Run the tests for what you changed, lint and types.

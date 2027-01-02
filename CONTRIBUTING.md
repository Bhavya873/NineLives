# Contributing to Nine Lives

Nine Lives is a browser driving game where an AI fires a car's 10 cold-gas thrusters automatically, so the car always lands on its wheels. Today one Rust physics sim (Rapier) is used for both default RL training (Python, PPO) and the game (wasm + three.js). Both will move to MuJoCo, and Rapier will be removed ([ADR-004](docs/adr/004-mujoco-simulator-in-cpp.md)).

Read [`SPEC.md`](SPEC.md) first. It is the source of truth for what the project builds. This file covers how to work on it. Decisions and experiment logs live in [`docs/DECISIONS.md`](docs/DECISIONS.md) and [`docs/EXPERIMENTS.md`](docs/EXPERIMENTS.md).

## Layout

- `crates/nl-rules` holds the world-free rules: configs, car state, conventions, courses, events, observation, reward, thrusters, tank, modes, scenarios and the driver bot. It has no physics engine.
- `crates/nl-sim` holds the Rapier car, world and ground queries, and what flies a world: episodes, training, eval runs.
- `crates/nl-control` holds the Controller trait, Off, Manual, Pd and thruster allocation. It and `nl-policy` build without Rapier ([ADR-006](docs/adr/006-rules-without-a-physics-engine.md)); `scripts/check.sh` fails if that changes.
- `crates/nl-policy` loads the policy JSON and runs the MLP forward pass.
- `crates/nl-practice` practises a player's crash moments on their copy of the policy (SPEC §9.14). It is not in the game.
- `crates/nl-py` is the PyO3 module `ninelives_sim` (BatchedSim).
- `crates/nl-wasm` is the wasm-bindgen `Game` API.
- `crates/nl-moments` is the optional server that stores shared play moments; `deploy/` holds its image and the nginx setup.
- `cpp/` is the car in MuJoCo: a C++20 library, the `ninelives_mujoco` Python module and their tests (ADR-004).
- `python/ninelives` holds the Gymnasium/SB3 env, train, eval, export and charts.
- `assets/car/car.urdf` is the car for MuJoCo and other robot tools, and `car_reported.urdf` the second car (`docs/reported-car.md`). Both are generated from `configs/`; do not edit them by hand.
- `assets/car/model/` is the licensed car model as its author made it (`THIRD_PARTY_NOTICES.md`); do not edit it. `web/public/car/` is what `web/scripts/build-car-model.mjs` makes of it.
- `web/` is the Vite + TypeScript + three.js game.
- `configs/` holds the TOML configs, `configs/train/*.yaml` training setups and `configs/parts/<part>/*.yaml` their presets (`docs/training-setup.md`).
- `courses/` holds the course JSON.
- `sql/` holds the queries over the tables of recorded runs.
- `docs/` holds the decision log, experiment log, design notes and, in `docs/ideas/`, one record per idea.

## Golden rules

1. **Physics lives in Rust:** the engine side in `crates/nl-sim`, the rules (thruster forces, the air tank, events, observations and rewards) in `crates/nl-rules`. They are never re-implemented in Python or TypeScript. Python and the browser call into Rust. The one second copy is `cpp/`, the MuJoCo simulator (ADR-004): a change to a rule it repeats changes both.
2. **Determinism.** While Rapier is here, it runs with `enhanced-determinism`. Use only a seeded `ChaCha8Rng`; no system time, `thread_rng` or `HashMap` iteration in sim logic. The golden-trace test must pass on native and wasm.
3. **Conventions** (SPEC section 4): SI units; world +Y up; car body frame +X forward, +Y up, +Z right; `dt = 1/120`, control at 60 Hz; nozzle order `L_FL L_FR L_RL L_RR S_FL S_RL S_FR S_RR B_L B_R`; wheel order `FL FR RL RR`.
4. **The observation layout** is defined once in Rust (`ObsSpec`, 41 values in v1). Any change bumps the schema hash. Python, the exporter and the browser all check the hash.
5. **Write the sign test first.** When you add or change a force, torque or frame transform, write the unit test that pins its sign before the code.
6. **Configs, not constants.** Tunable numbers go in `configs/*.toml` (vehicle, modes, reward, scenarios). Code holds no magic numbers that the spec marks *(start)*.
7. **No branding.** Do not use real car-maker or space-company names, logos or car shapes in code, assets or UI.
8. **Offer only what works.** Every training setting belongs to one part in `python/ninelives/setup_parts.py`, and one that training cannot run is refused with the reason. A change that makes something new work (wind, a stage, a controller) adds it to its part there, and its presets under `configs/parts/`.
9. **Do not commit** training checkpoints (`runs/`), large binaries or secrets. `models/policy.json` and `results/*.json|csv|svg` are committed. Training runs locally, so checkpoints stay in `runs/` on the training machine (ADR-003); the only committed checkpoints are the 8 or fewer viewer exports under `web/public/checkpoints/` (SPEC section 9.12).

## Setting up

`scripts/install.sh` ([README](README.md#set-up)) checks the system tools, makes `.venv` from this system's lock file, installs `python/` into it as editable, and builds both modules with the `python-module` and `cpp-build` steps of `check.sh`. It never uses `maturin develop`. A `.venv` made with another Python is left as it is, and the script stops.

**Two lock files** hold the same packages: `python/requirements-dev-macos.lock` for macOS arm64 and `python/requirements-dev.lock` for Linux x86_64, which CI and Daily also read. They differ in one version:

| Package | macOS | Linux | Why |
|---|---|---|---|
| torch | 2.16.0 | 2.16.0+cpu | Linux takes the build without CUDA from download.pytorch.org, because training runs on the CPU. macOS has no CUDA, and PyPI's build is the one for it. |

The macOS versions are the ones `pip freeze` printed for the development Mac's venv on 2027-01-01. That venv also holds boto3, botocore, foxglove-schemas-protobuf, jmespath, moto, py-partiql-parser, py4j, pyspark, responses, s3transfer and xmltodict, which `python/pyproject.toml` does not ask for; neither lock has them.

## Commands

```bash
# Rust
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
cargo run -p nl-sim --example drive
cargo run --release -p nl-control --example eval -- --controller pd --stage A --mode realistic --episodes 1000 --seed 0
cargo run --release -p nl-practice --example practice_gain   # results/practice_gain.json, about 15 min

# Python, in the venv of scripts/install.sh (source .venv/bin/activate)
ruff check python && pytest python/tests
python -m ninelives.train --config configs/train/base.yaml --run-id <name>
python -m ninelives.train --config configs/train/base.yaml --run-id <name> --mlflow   # tracked in mlruns/
python -m ninelives.training_setup show configs/train/example.yaml   # also list, check, diff
python -m ninelives.eval --controller ai --stage A --mode realistic --episodes 1000 --seed 0
python -m ninelives.export --run runs/<name> --out models/policy.json
python -m ninelives.export --run runs/<name> --out runs/<name>/policy.json --mlflow   # register it
python -m ninelives.promote --report <candidate.json> --best <best.json> --margin <points>   # champion if the keep rule passes
python -m ninelives.export --onnx runs/policy.onnx   # the committed policy as ONNX
python -m ninelives.onnx_parity   # ONNX against Rust, into results/onnx_parity.json
python -m ninelives.charts
python -m ninelives.car_urdf      # assets/car/car.urdf, after changing vehicle.toml or car_model.toml
python -m ninelives.car_urdf --car reported   # assets/car/car_reported.urdf, after changing vehicle_reported.toml or car_model.toml
python -m ninelives.car_picture   # docs/images/car-urdf.png (needs OpenGL)

# MuJoCo simulator (C++; CMake, the venv's mujoco and pybind11, and the system's protobuf and zstd:
# `brew install protobuf zstd`, or `apt-get install libprotobuf-dev protobuf-compiler libzstd-dev`;
# the first configure downloads the pinned MCAP headers)
cmake -S cpp -B build/cpp -DPython_EXECUTABLE=$PWD/.venv/bin/python
cmake --build build/cpp -j
ctest --test-dir build/cpp --output-on-failure
# the same tests under AddressSanitizer and UndefinedBehaviorSanitizer
cmake -S cpp -B build/cpp-sanitize -DPython_EXECUTABLE=$PWD/.venv/bin/python -DNINELIVES_SANITIZE=ON -DNINELIVES_PYTHON=OFF -DCMAKE_BUILD_TYPE=Debug
cmake --build build/cpp-sanitize -j
ctest --test-dir build/cpp-sanitize --output-on-failure
# and under ThreadSanitizer (it cannot see inside the prebuilt MuJoCo library)
cmake -S cpp -B build/cpp-tsan -DPython_EXECUTABLE=$PWD/.venv/bin/python -DNINELIVES_TSAN=ON -DNINELIVES_PYTHON=OFF -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build/cpp-tsan -j
ctest --test-dir build/cpp-tsan --output-on-failure
# training and eval on MuJoCo (also `simulator: mujoco` in a training YAML). They find the module
# in build/cpp/python by themselves; a command that imports it directly still needs PYTHONPATH.
PYTHONPATH=build/cpp/python pytest python/tests/test_mujoco_batch.py
python -m ninelives.eval --controller pd --stage A --simulator mujoco
PYTHONPATH=build/cpp/python python -m ninelives.measure_reported_car   # results/reported_car.json (docs/reported-car.md)
PYTHONPATH=build/cpp/python python -m ninelives.measure_air_model      # results/air_model.json, the two air models
# where each controller starts to fail as delay, mass, grip or a nozzle changes
PYTHONPATH=build/cpp/python python -m ninelives.robustness_sweep        # results/robustness_sweep.json
# PD and the Hybrid on every stage under rising wind and shoves (docs/EXPERIMENTS.md); about 40 minutes
PYTHONPATH=build/cpp/python python -m ninelives.outside_force_sweep     # results/outside_forces.json
# does the car still fly: PD and the shipped AI against results/flight_check/ (see below)
PYTHONPATH=build/cpp/python python -m ninelives.flight_check
# training to replay as one run (see "The whole chain" below)
PYTHONPATH=build/cpp/python python -m ninelives.whole_chain
# count the generated scenarios, score PD on them and draw them (docs/training-setup.md)
PYTHONPATH=build/cpp/python python -m ninelives.scenario_count --car reported --first-seed 20600000 --count 50
PYTHONPATH=build/cpp/python python -m ninelives.scenario_report   # results/generated_scenarios.json
PYTHONPATH=build/cpp/python python -m ninelives.scenario_sheet    # needs OpenGL
# record runs as MCAP files and fly one again (docs/recording.md)
python -m ninelives.eval --controller pd --simulator mujoco --record failed
python -m ninelives.replay_recording runs/recordings/pd_A_realistic/seed_8.mcap
# Parquet tables of a batch, the space runs take, and the storage comparison (docs/run-analysis.md)
PYTHONPATH=build/cpp/python python -m ninelives.run_tables results/mujoco/eval_pd_A_realistic.json
python -m ninelives.run_space
PYTHONPATH=build/cpp/python python -m ninelives.measure_run_tables   # results/run_tables.json
# likely causes of failed runs, and the check with planted faults (docs/run-analysis.md)
PYTHONPATH=build/cpp/python python -m ninelives.measure_failure_causes  # results/failure_causes.json
PYTHONPATH=build/cpp/python python -m ninelives.planted_faults          # results/planted_faults.json
# one record per idea: prediction, rule, result and recordings (docs/ideas.md)
python -m ninelives.ideas list
# policies on the same seeds: runs fixed and broken, better or worse (docs/run-analysis.md)
python -m ninelives.compare_policies --baseline <runs.parquet> --candidate <name> <runs.parquet>
PYTHONPATH=build/cpp/python python -m ninelives.measure_mujoco_batch   # results/mujoco_batch_speed.json
# throw the car at obstacles (docs/research/hard-hits.md)
build/cpp/hard_hits .                                                   # results/hard_hits.json
# throw both cars at the scenario generator's shapes, for the top speeds in obstacles.toml
cargo run --release -p nl-rules --example obstacle_throws -- build/obstacle_throws.toml
build/cpp/hard_hits . --shapes build/obstacle_throws.toml --car current   # results/obstacle_hits_current.json
build/cpp/hard_hits . --shapes build/obstacle_throws.toml --car reported  # results/obstacle_hits_reported.json
# drop the car, let PD land it, save the video (needs ninelives_sim and OpenGL)
PYTHONPATH=build/cpp/python python -m ninelives.mujoco_drop --out build/drop.webp
# after changing a rule both sims share
UPDATE_ACTUATOR_TRACE=1 cargo test -p nl-sim --test actuator_trace
UPDATE_PRESSURE_TRACE=1 cargo test -p nl-sim --lib pressure_trace   # the pressure air model's

# Web
cd web && npm install
npm run wasm        # builds crates/nl-wasm into web/src/wasm (release: + wasm-opt)
npm run test:wasm   # Node tests: wasm golden trace + Game API
node scripts/measure-tick.mjs   # after npm run wasm:release: ms per tick
node scripts/build-car-model.mjs   # web/public/car/, after changing the model or the script
node scripts/measure-car-fit.mjs   # results/car_model_fit.json: drawn car against collision shape
npm run dev         # local game
npm run lint && npm run build
npx playwright test
```

## The whole chain

Each tool has its own tests; `python -m ninelives.whole_chain` checks that they still work together. In a new folder under `runs/whole_chain/` it trains a tiny policy (`configs/train/whole-chain.yaml`, Stage A on MuJoCo), exports it and compares the ONNX file with the JSON, scores it beside PD on seeds 28,630,000 to 28,630,099, records a few runs, builds their tables, flies one recording again, writes a Runs page folder and compares the tiny policy with PD (`ninelives.compare_policies`). It stops at the first step that fails and names it. `--config` and `--car` choose another setup or car, and `--out` another new folder. It needs `ninelives_sim`, `ninelives_mujoco` and the dev extra.

**The policy is only a test of the tools and flies badly.** It never goes to `models/` or the model registry, and these runs are not logged in `docs/EXPERIMENTS.md`.

A change to a format (policy file, ONNX graph, eval report, recording, run tables or Runs page data) must keep this command passing. `python/tests/test_whole_chain.py` runs it, so `pytest python/tests` does too, here and in GitHub's `pytest` jobs.

What it printed on an 8-core Mac (Apple M1 Pro) with a 1-minute load average of 18 (progress messages left out, the folder shortened):

```text
This policy is only a test of the tools and flies badly. Never ship or promote it.
writing to <repo>/runs/whole_chain/20270102T004008Z-ead2c9
This policy is only a test of the tools and flies badly. Never ship or promote it.
train: 2.9 s
export and ONNX parity: 0.6 s
score: 0.9 s
record: 0.3 s
run tables: 0.9 s
replay: 0.1 s
Runs page: 0.9 s
compare: 0.2 s
total: 6.7 s
PD: 72% landed, 28% crashed, of 100 seeds
test policy: 4% landed, 96% crashed, of 100 seeds
test policy against PD: worse, 0 runs fixed, 68 broken
wrote <repo>/runs/whole_chain/20270102T004008Z-ead2c9/summary.json
```

Starting Python and its libraries adds a few seconds: the whole command took 11.3 s. `summary.json` in that folder holds these times, both scores, the comparison's verdict and counts, the replay's result and the commit, settings, physics, controller, scenarios, car, policy and MuJoCo hashes.

## Checking that the physics did not move

A MuJoCo score is only as good as the physics it was flown on. The physics fingerprint flies a
fixed set of flights with set throttles and no controller, and hashes each one's end state and
events, so it sees changes to the code in `cpp/` and the Rust rules, which `physics_hash` (four
settings files) does not. After building both modules, save it before your change:

```bash
python -m ninelives.physics_fingerprint --save /tmp/before.json
```

Make the change, rebuild both modules, and compare:

```bash
python -m ninelives.physics_fingerprint --compare /tmp/before.json
```

It prints `same`, or `changed:` and the names of the flights that differ (exit 1). `--compare`
also takes a MuJoCo eval report, and `--car reported` checks the other car. A file from another
platform or MuJoCo version is refused (exit 2): results can differ between Mac and Linux, so
save and compare on one machine. It flies the repo's files as they are now, so it can differ
from a report made from a training setup's own texts.

The flights cover free fall, a flip, each nozzle, a tank running low, a ramp take-off, a wheel
landing, a hard hit, a scrape, Hop, Boost, wind, both air modes and one changed car
(`python/ninelives/physics_fingerprint.py`). A part the settings leave out, such as a nozzle
with no force, is listed under `skipped`. It does not cover observations, rewards,
controllers, control delay or sensor noise. A physics change that none of the flights reaches
leaves it the same: add a flight when you add such physics. Changing a flight, or a field or
name in an event, changes the fingerprint too.

Every MuJoCo eval flies it once per process and car. That added 0.089 s to a PD eval of 1,000 episodes on an Apple M1 Pro (1.416 s to 1.505 s, medians of 7 fresh processes each, load 3 to 5: `results/physics_fingerprint/eval_time.json`).

## Checking before you push

`scripts/check.sh` holds the check commands, for this machine and for GitHub, so the two cannot drift. Run it before you push:

```bash
scripts/check.sh                       # the parts a change since nightly can break
scripts/check.sh --all                 # every part
scripts/check.sh --device              # the quick checks for the files changed (see below)
scripts/check.sh --step cpp-sanitize   # one step, with its output as it comes
scripts/check.sh --affected web/bench  # which parts and jobs a file or folder can break
scripts/check.sh daily                 # the holes and cpp-memory checks (see Daily below)
```

It compares the working tree, uncommitted and untracked files included, with the merge base of `nightly`, and runs at most two parts at once. `NINELIVES_BUILD_DIR` moves the C++ builds and logs (default `build/`). `NINELIVES_VENV` names the venv (default `.venv`); it is only read, and the Rust module is built into `target/pymod`. Set up first: the venv, and `cd web && npm ci`. A failed run ends with each failed step, how to repeat it and its last lines; full logs are in `build/check/`.

Every run first scans for secrets, even when no part is affected. The `python` part also checks types.

**Tools.** `check.sh` fetches basedpyright (and the Node it runs on), gitleaks and osv-scanner into `~/.cache/ninelives-tools`, each checked against a SHA-256 committed in the script, for macOS arm64 and Linux x86_64. Nothing is installed into the venv and nothing needs `sudo`. A download that fails prints `NOT RUN` here and fails on GitHub; a wrong checksum fails everywhere. To update a tool, change its version, URL and both checksums in `tool_release`, taking the checksums from the publisher (the release's checksum file, or PyPI) and comparing them with what you download. Old folders in the cache can be deleted at any time.

A change under `cpp/`, `configs/` or `assets/` also runs the C++ tests plain and sanitized, and again with GCC in Ubuntu (`cpp/linux.Dockerfile`), where GitHub's compiler reports errors Apple clang does not. That needs Docker (`colima start`); if Docker does not answer within 30 seconds, the script prints `NOT RUN` and goes on. On an Apple-silicon Mac the container is arm64 and GitHub's runner is x86-64, so it says nothing about floating-point results.

`NINELIVES_SHARD=2/4` makes `mujoco-pytest` and `web-e2e` run one part of their tests, as GitHub's parallel jobs do. Unset, they run all of them.

**Quick checks.** `--device` is what one machine runs before a change is pushed to be tested on GitHub. It runs one step at a time, and picks by the files changed since the merge base of `nightly` (every file without one):

- Always the secrets scan. Here a scan that could not run is a failure, because pushed work is public.
- Rust (`crates/`, `*.rs`, the workspace's `Cargo` files, `clippy.toml`, the toolchain): format, clippy, and `cargo test` for each changed crate.
- Python (`python/`): ruff and types, then the changed test files and `test_<module>.py` of each changed `ninelives` module, after building the Rust and C++ modules they import.
- Web (`web/`): `npm ci` if the packages are missing or old, lint, the wasm module (its types are imported), and type checks.

Everything else, other tests included, is left to GitHub.

Browser tests, wasm size, TSan, the flight check, the speed sweep and the Docker images are left to GitHub. Run one by its step name (`--steps` lists them) when your change is likely to break it.

### Types

`scripts/check.sh --step python-types` runs basedpyright on `python/ninelives` as Python 3.12 on Linux (`[tool.basedpyright]` in `python/pyproject.toml`). The errors that were there when the check was added are in `python/.basedpyright/baseline.json` and pass; a new one fails, and no run rewrites that file. The baseline matches by file, rule and column, not by line, so fixing an old error and adding one of the same rule at the same column of the same file would pass. The compiled modules are typed by the stubs in `python/typings/`, so the result does not depend on whether they are built.

To update the baseline on purpose, after fixing old errors or accepting one that cannot be fixed, run this and commit the file with the reason:

```bash
node=$(scripts/check.sh --tool-folder node)/nodejs_wheel/bin/node
"$node" "$(scripts/check.sh --tool-folder basedpyright)/basedpyright/index.js" --project python --pythonpath .venv/bin/python --writebaseline
```

### Secrets

`scripts/check.sh --step secrets` runs gitleaks on the change's commits (since the merge base of `nightly` here; on GitHub, since what `changes` compares with) and on what is staged, changed or untracked. Ignored files are not scanned. Findings are redacted. With nothing to compare with, as on `main`, the whole history of `HEAD` is scanned.

If it finds a real key, revoke the key first: removing the commit does not take the key back. For a false positive, put `gitleaks:allow` in a comment on that line, or, for a commit already made, add the finding's `Fingerprint` to `.gitleaksignore`.

### Adding a check, a job or a path

- **A check:** write `step_<name>` in `scripts/check.sh`, add the name to `step_names`, and call it in `run_part` if it runs locally (or in `run_daily`, with a job in `daily.yml` and the name in `DAILY_STEPS` in the test). In `ci.yml`, call `scripts/check.sh --step <name>`; setup (installs, `sysctl`) stays in `ci.yml`. In `python/tests/test_check_script.py`, add the command's signature to `SIGNATURES`, and the name to its job in `JOB_STEPS`, or to `LOCAL_ONLY_STEPS` if GitHub does not call it. A C++ step that the container should run too goes into the `CMD` of `cpp/linux.Dockerfile`.
- **A Python test file:** nothing to do. `python/tests/shards.py` deals it to a shard; add its seconds there if it takes more than about 4.
- **A job:** put it in the group whose changes can break it. In `ci.yml`, give it `needs: changes` and the same `if:` as the group's other jobs, and add it to the `needs` and `PASSED` of the group's gathering job. In the test, add it to `GROUPS` and `JOB_STEPS`. Keep it under 4.5 minutes, and keep at most 20 jobs at once: a short job can wait for another short one by naming it in `needs`.
- **A group:** add it to `JOBS` and `ALL_TARGETS` in `check.sh` and to the lines of `targets_for_path` that can break it. In `ci.yml`, add an output of `changes` and a gathering job. Add it to `JOBS` in the test.
- **A path:** add a line to `targets_for_path`, above any wider line that would match first, and a case to the test. Narrow it only after finding every reader of the folder: tests, `include_str!`, web imports and Dockerfile `COPY` lines. A path that is not listed runs everything.

### Check times

Seconds of wall time on the 8-core Mac, warm (every build already done once), one run each. "Old" is the commands used before `check.sh`; "load" is the 1-minute load average when the run started. The Mac was **not idle**: another training run held about three cores.

| Part | Old | Load | New | Load | New runs |
|---|---|---|---|---|---|
| rust | 142 | 27 | 137 | 36 | format, clippy, cargo test |
| web | 22 | 16 | 24 | 15 | lint, wasm, wasm tests, build |
| cpp | 22 | 16 | 173 | 14 | build, ctest, sanitizers, GCC in Ubuntu |
| python | 483 | 11 | 512 | 16 | ruff, module, pytest (with the C++ build) |
| `--all` | 669 (sum of the four) | 11 to 27 | 652 | 19 | two parts at once |

The aims on a warm, idle Mac are 3 minutes for web, 8 for python or cpp and 12 for `--all`. Under this load web, cpp and `--all` were within them and **python was over** (8.5 minutes, nearly all of it pytest). clippy, cargo test, pytest and ctest stay local whatever they take.

The type, secret and daily checks were measured later, on the same Mac, one run each:

| Step | Seconds | Load | Limit | Notes |
|---|---|---|---|---|
| python-types | 10 (15 inside `--all`) | 19 | 30 | tools already fetched |
| secrets | 1 | 18 | 10 | one change; the whole history (785 commits) took 49 |
| daily | 62 | 18 | 900 | holes, and the sanitizer tests built from nothing |

On GitHub, in seconds. "Before" is each job's wall time in runs 53019355086 and 53029397940, when each group was one job. "Now" is each split job's run time in attempt 2 of run 53047345435, with **all caches full**, GitHub otherwise quiet and both images built; the wait for a runner is not counted. `python-checks` (a typing error on `nightly`, since fixed) and one of the `pytest` jobs (a test that refused the trial branch's own edit) failed in it. The browser shards are split by the times of each test from run 53043541371, the first of the split jobs.

| Group (before) | Job | Now |
|---|---|---|
| rust (192, 323) | rust-checks | 162 |
| | rust-control | 192 |
| python (396, failed early) | python-checks | 29 (failed) |
| mujoco (843, 847) | pytest, each of 4 | 119 to 170 (one failed) |
| | cpp-test | 141 |
| | cpp-sanitize | 126 |
| | cpp-tsan | 126 |
| web (1645, 1070) | web-checks | 73 |
| | web-e2e, each of 8 | 120 to 193 |
| | web-size | 149 |
| docker (660, 548) | sharing | 117 |
| | game | 241 |
| secrets (39) | secrets | 26 |

The whole run took 258 (4.3 minutes), and the last job other than the images' ended at 224; `changes` took 6 and each gathering job 2 to 4. A normal push takes under 5 minutes. These take longer:

- **Cold caches or changed lock files, about 6.5 to 7.5 minutes.** The first run of all (53043541371, empty caches) took 383. Attempt 1 of run 53047345435 missed the caches of the `pytest` modules and of the images and took 438: `pytest` 220 to 249, `game` 422 and `sharing` 303, those two also writing their caches. Without the images it took 267. A changed lock file was not timed by itself, so for it this is an estimate. About 150 s of `game` is `wasm-opt`. Caches also miss on the first run on `main`, or of a pull request to `main`, whose lock files differ from `main`'s: those cannot read `nightly`'s caches, a pull request writes none of its own, and GitHub deletes a cache that nothing read for 7 days.
- **Two runs overlapping, about 6 minutes.** Run 53044595168 shared GitHub's 20 jobs with a run of `nightly` and took 369, with jobs waiting up to 146.

## GitHub's tests

`.github/workflows/ci.yml` runs on pull requests and on pushes to `main`, `nightly` and `nightwatch/test`. A newer commit cancels the older run of a pull request. On `nightly` the run in progress finishes and only the newest commit waits; on `main` and `nightwatch/test` every commit is run.

**The shared test branch.** Nightwatch, the runner that works on cards overnight, force-pushes the exact merge commit of a card to `nightwatch/test` and moves `nightly` to it only if CI passes that commit. Each commit there has its own concurrency group, so a later push does not cancel an earlier run.

The `secrets` job is never skipped. A first job, `changes`, reads the table in `scripts/check.sh`, and each group of jobs (`rust`, `python`, `mujoco`, `web`, `docker`) runs only if the change can break it. `main` runs every group. A pull request is compared with its merge base. `nightly` and `nightwatch/test` are compared with the newest commit they build on whose CI passed, looked for on `nightwatch/test` first and then on `nightly`; without one, every group runs. So when `nightly` moves to a commit that passed on `nightwatch/test`, no group runs again, and a commit pushed straight to `nightly` is still tested. A job skips only on an exact `false` from a `changes` job that passed.

**Groups.** Each group is split into jobs that run side by side ("Check times" lists them). The jobs with the groups' own names do no work: each waits for its group and fails unless every job of it passed, or `changes` said that the change cannot break it. The protection of `main` requires those five names, so keep them.

**Shards.** `python/tests/shards.py` deals the Python test files over 4 `pytest` jobs, and `web/scripts/e2e-shard.mjs` the browser tests over 8 `web-e2e` jobs, one test at a time in each. To change a number, change the `shard:` list in `ci.yml`; tests check that every shard is there and that every test is in exactly one. The browser tests use the `wasm-e2e` cargo profile: optimised, with the debug build's assertions and overflow checks. `web-checks` runs the Node tests on the plain debug wasm.

**Install.** `install-linux` (a bare `ubuntu:24.04` container) and `install-macos`, both in the `mujoco` group, run only `scripts/install.sh` and the lines it prints, then score 20 seeds on MuJoCo with every run recorded and replay one. They use no cache and build everything from nothing, so the 4.5-minute aim does not cover them; they have not been timed.

**Jobs at once.** GitHub runs at most 20 for this account. A push uses 18, and 20 with the images. To stay there, `rust-checks` starts after `secrets`, `cpp-tsan` after `python-checks`, `cpp-sanitize` after `web-checks`, `install-linux` after `cpp-test` and `install-macos` after `web-size`, whatever the first one's result. The day's first push to `nightly` also starts Daily, which takes one place, so if that push builds the images too, one job waits for a place. Until `nightly` has passed CI once, every push runs every group, images included.

**Images.** The `docker` group (`docker.yml`) runs on `main`, on pull requests to `main`, when a file that shapes the images' build changed (Dockerfiles, `deploy/`, lock files, manifests, the toolchain, the web build's settings), and once a day (see Daily). Other pushes to `nightly` skip it, so a source change that breaks only the image can show up to a day later. For that reason the gathering job is called `docker` only on `main` and on pull requests to `main`, and `docker (not for main)` elsewhere: a push to `nightly` that skipped the images must not satisfy the protection of `main`, which looks at the commit.

**Caches.** `.github/actions/` holds the set-up steps: Rust and its compiled dependencies, the whole venv, `node_modules` and Ubuntu packages, each keyed by its lock file or image. No action there calls another: GitHub loses the inputs of a step that saves a cache in an inner one. `cpp-test` saves the Rust and C++ modules, keyed by everything they are built from, the Python version and the Ubuntu release (`.github/actions/module-cache-keys`), and the `pytest` jobs build them only when that changed. Only `main`, `nightly` and `nightwatch/test` write caches, one job for each, because GitHub keeps 10 GB in all. For Docker only the stages up to `deps` are cached, written by `main`, `nightwatch/test` and Daily.

The `pytest` jobs run all of `python/tests` with `NINELIVES_REQUIRE_MODULES=1`: pytest then stops if `ninelives_mujoco`, `mcap_protobuf` or `mlflow` cannot be imported, where without it their tests skip.

### Daily

`.github/workflows/daily.yml` holds three checks that are not run on every change:

- **holes:** osv-scanner looks up every package in `Cargo.lock`, `python/requirements-dev.lock` and `web/package-lock.json` on osv.dev.
- **cpp-memory:** the C++ tests under AddressSanitizer and UndefinedBehaviorSanitizer, with `NINELIVES_TEST_SEED` set to the UTC date, so that `test_batch.cpp` drops the car differently each day. Unset, the seed is 0, the drops every other run uses.
- **docker-images:** both deploy images and their smoke tests, as in the `docker` group.

GitHub runs schedules only from `main`, so a push to `nightly` starts it. The jobs run one after another, whatever the result of the one before, to leave places for `ci.yml`. Each does nothing if it has already passed that day, so the day's first push runs it and a failure runs again at each push until it is fixed. No push means no run.

**Reading a failure.** It shows as a failed run named `Daily` on the `nightly` commit (the repository's Actions tab). Open the failed job's log.

- `holes` lists each advisory with its package and fixed version. Update the lock file to a fixed version if every check still passes. Otherwise add it to `osv-scanner.toml` with its `id`, a `reason` and an `effectiveUntil` date at most 30 days away; a test refuses any other shape, and after that date the advisory fails the check again. To repeat: `scripts/check.sh --step holes`.
- `cpp-memory` prints the seed before the tests and in a failure. Repeat it with `NINELIVES_TEST_SEED=<seed> scripts/check.sh --step cpp-sanitize`. A seed that breaks a limit is a finding: fix the cause, not the limit.

`scripts/check.sh daily` runs `holes` and `cpp-memory` here, with today's seed unless one is set.

**Updating a Python pin:** change it by hand in both lock files, and in `cpp/linux.Dockerfile` if it is installed there, then run `scripts/install.sh` and the tests in a new clone. `holes` reads the Linux lock only; the macOS lock holds the same releases.

**`web/package.json` `overrides`:** `minimatch` is forced to 11, which ESLint does not yet ask for, because no 10.x release fixes its advisories. Remove the override when ESLint moves to 11.

### The flight check

The `cpp-test` job runs `python -m ninelives.flight_check`: PD and the shipped AI on MuJoCo, stage A, realistic, seeds 0 to 999. It fails if either one succeeds in more than 30 runs (3 points) fewer than in the baseline.

**Reading it.** For each controller it prints the baseline and this run: successful runs, crashes by cause, mean air used per run, and how many seeds ended differently (success or crash cause). Changed seeds do not fail the check by themselves. A `... differs` line names an input that is not the baseline's (physics, controller settings, policy, car model or MuJoCo version), which is the first place to look. It exits with 1 when the check fails and 2 when it could not run.

**Updating the baseline** after a change that is meant to move the figures: run the check and read what it prints, commit the change, then run `python -m ninelives.flight_check --update-baseline` and commit `results/flight_check/` on its own, with the reason in the message.

**Adding the Linux baseline.** Linux can fly differently from macOS. Until `results/flight_check/linux.json` exists, Linux compares with `macos.json`. Download the `flight-check-linux` artifact from a GitHub run of `main` or `nightly`, check its figures and `git_sha`, and commit its `linux.json` unchanged as `results/flight_check/linux.json`. Once that file exists, a physics change has to update it too, from the same kind of download.

**The calm-run rows for Linux.** `test_calm_runs_end_as_they_did_before_wind_was_added` (`python/tests/test_mujoco_stages.py`) compares PD on Stage D with rows flown before wind was added. macOS uses the published `results/mujoco/eval_pd_D_realistic.json`, Linux x86-64 uses `eval_pd_D_realistic_linux_x86_64.json` beside it, and the test fails on any other platform. The Linux file holds seeds 1500000 to 1500007 as commit `8b611c8` flew them on GitHub's Linux x86-64 (run 53031776765), built with `car_model.cpp` and `hits.hpp` from `2057195`, which GCC needs and which change no arithmetic.

**What it can catch.** `test_weaker_nozzles_fail_the_check` cuts every nozzle's force and compares with an uncut flight on the same machine. Measured on macOS (successful runs of 1000):

| Nozzle force cut | PD | AI | Check |
|---|---|---|---|
| none | 729 | 691 | |
| 10% | 702 | 624 | fails (AI) |
| 20% | 659 | 535 | fails |
| 30% | 596 | 457 | fails |
| 50% | 429 | 189 | fails |

The smallest cut tried that fails is 10%; smaller cuts were not tried. PD reads the same config, so it knows the nozzles are weaker, which the AI does not.

## The Rust version

`rust-toolchain.toml` pins one exact version, so this machine, GitHub and the Docker images lint and build with the same compiler. To update it:

1. Set the new version in `rust-toolchain.toml`, in `.github/actions/setup-rust/action.yml`, and in the `FROM rust:` lines of `Dockerfile` and `deploy/moments.Dockerfile`. `pytest python/tests/test_rust_version.py` names any that differ.
2. Run `cargo clippy --workspace --all-targets --locked -- -D warnings` and `cargo test --workspace --locked`, and fix what the new version reports.
3. Build both Docker images (the commands are at the top of each Dockerfile).

The `Dockerfile` fetches wasm-bindgen's released program, checked against a SHA-256. When its version in `Cargo.lock` changes, set `WASM_BINDGEN_VERSION` and both checksums there; `test_rust_version.py` fails until the version matches, and the image build until the checksum does.

## Checks before you call something done

`scripts/check.sh` is clean. Beyond what it runs:

- If you touched `cpp/`, the URDF or a config it reads: the tests pass under ThreadSanitizer (`scripts/check.sh --step cpp-tsan`).
- If you touched web or wasm: Playwright passes (`scripts/check.sh --step web-e2e`).
- Log any training run in `docs/EXPERIMENTS.md`: date, config, seed, steps, wall time, results, notes.
- For RL changes, watch a clip or the browser replay, not just the score. Reward hacking shows up in behaviour first.

## Review rules

A reviewer fails a change that breaks one of these:

- **The same seed gives the same result.** Nothing in a simulation, a training run or an exam depends on time, unseeded randomness, thread timing or iteration order of an unordered map.
- **Exam seeds and held-out obstacles never reach training.** Training, tuning and the experiment loop must not sample them, directly or through a generator that can produce them.
- **No test, limit or baseline is weakened to pass.** That covers skips, wider tolerances, fewer seeds, lower bars, disabled lints and a regenerated golden trace or baseline without a stated reason.

## Style

- **Rust:** the pinned toolchain, `rustfmt` defaults, no `unwrap()` in library code outside tests (use `Result` with `thiserror`), `f32` in sim code.
- **Python:** type hints, `ruff`, small modules, no physics code.
- **C++:** C++20, warnings are errors, `-ffp-contract=off`, RAII for every MuJoCo object, no raw `new`/`delete`, no globals, `const` by default, errors are `ninelives::Error` with a message that names the problem. The core library stays free of Python, threads, file access and platform calls.
- **TypeScript:** strict mode, ESLint + Prettier, no framework, rendering separated from input and HUD.
- Keep functions small and named for what they do.

### Readability

Readable beats clever, everywhere. A new teammate should follow any file without help.

- **Names say what and in what unit:** `speed_m_s`, `air_left_kg`, `tilt_rad`. One-letter names only for loop indices or maths copied from a SPEC formula.
- **Small pieces:** a function does one thing and fits on a screen (about 40 lines). A file covers one concept (`tank.rs`, `valve_lag.rs`).
- **Plain constructs:** structs, enums, `for` loops and `match`. No home-made macros, no generic or trait-object gymnastics, no iterator chains longer than about three steps, no lifetimes beyond the obvious. Traits only where SPEC asks for one (`Controller`), or where two physics engines must answer the same question (`Ground`, ADR-006).
- **Comments:** every public item has a `///` (or docstring/JSDoc) comment saying what it is and its units. Inline comments explain why. A formula cites its SPEC section, e.g. `// SPEC §7.5: mass flow = force / exhaust speed`.
- **Module header:** every file starts with 2-4 lines saying what it does and how it fits in.
- **Errors** tell a person what to fix: "course.json: piece 4 'ramp' is missing 'length'".
- **Tests read like examples:** `firing_front_left_lift_raises_left_front_corner`, arranged as arrange / act / assert.
- **Python:** functions over classes unless a class is needed (Gymnasium/SB3 interfaces). **TypeScript:** plain functions and modules; keep three.js setup apart from game logic.

## Gotchas

- While Rapier is here: its vehicle and query APIs change between releases. Read the docs for the pinned version (`DynamicRayCastVehicleController::update_vehicle` takes the query pipeline).
- Raycast wheel rays point "down" in the body frame, so on an inverted car they point up. Count wheel contact only when the car is upright enough (SPEC section 7.3).
- SB3 expects actions in [-1, 1]; the sim maps them to throttles in [0, 1].
- Export VecNormalize statistics with the policy, or the browser policy will act on unnormalized inputs.
- Apple clang 15's AddressSanitizer crashed at start-up on macOS 27. Apple clang 21 works: the sanitizer build runs on the Mac.
- The sanitizer and TSan builds also turn on the standard library's own checks (`_GLIBCXX_ASSERTIONS`, `_LIBCPP_HARDENING_MODE`), so a read past the end of a span stops the test. Do not use `_GLIBCXX_DEBUG`: it breaks linking with protobuf.
- Wrap all `localStorage` access in try/catch.

## Branches and pull requests

Use one short-lived branch per small feature, off `main`, and one pull request per branch. Aim for under 400 changed lines, excluding lockfiles. A pull request description says what and why, how to test it, which SPEC section it covers, and includes a screenshot or GIF for anything visual.

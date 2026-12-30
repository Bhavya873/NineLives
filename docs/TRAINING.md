# Training guide

How to train, resume and inspect the Nine Lives policy on your own machine (ADR-003, BUILD-PLAN §5.3). Training runs on the CPU; checkpoints stay in `runs/` (gitignored) on that machine.

## One-time setup (macOS, Linux)

```bash
# Python 3.11 or 3.12 (for example: pyenv install 3.12.11)
python3.12 -m venv .venv
.venv/bin/pip install -e "python[dev]"
VIRTUAL_ENV=$PWD/.venv .venv/bin/maturin develop --release -m crates/nl-py/Cargo.toml
.venv/bin/pytest python/tests        # about 10 s; includes a 20k-step smoke train
```

On Linux you can install the exact CI versions instead: `.venv/bin/pip install -r python/requirements-dev.lock` (CPU-only torch), then `pip install -e python`.

Rebuild the Rust module (the `maturin develop` line) after any change under `crates/`.

**macOS with an iCloud-synced Desktop or Documents folder:** macOS marks `.pth` files there as hidden, and Python 3.12 skips hidden `.pth` files, so `import ninelives` fails outside pytest. Either run commands with `PYTHONPATH=python` (as below) or clear the flag with `chflags nohidden .venv/lib/python3.12/site-packages/*.pth`.

## Train

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.train \
    --config configs/train/base.yaml --run-id stage-a-001 --max-minutes 60
```

- `--max-minutes N` saves and stops after N minutes of wall time. Without it the run goes to `total_steps` in the config.
- Ctrl-C also saves `runs/<run-id>/latest/` before exiting.
- Starting a run id that already exists is refused, so a run is never overwritten by accident.
- `--total-steps N` overrides the config's `total_steps` (the M7 full run: `--total-steps 150_000_000`).

### Settings that matter under the quiet-throttle success rule
- `curriculum.promote_on: eval` (the default) promotes a stage from a deterministic eval at each checkpoint, on fresh seeds each time. `training` judges the window of training episodes instead, and their exploration noise alone breaks the quiet rule, so it never promotes.
- `ppo.initial_action_bias: -1` and `ppo.log_std_init: 0` start each throttle's mean at the edge of zero: the deterministic policy idles at 0 while samples still fire.
- `reward.toml` `success` pays once per success, which is what rewards a quiet landing (EXPERIMENTS m7-full-002).

## Resume

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.train \
    --config configs/train/base.yaml --run-id stage-a-001 --resume --max-minutes 60
```

This continues from `runs/<run-id>/latest/`: the model, the `VecNormalize` statistics, the curriculum level and its success window, and the step count. Episode seeds are re-drawn from `seed + steps`, so a resumed run does not replay old episodes. PPO on CPU is close to repeatable but not bit-exact across a resume.

## What a run writes

```
runs/<run-id>/
  config.yaml          copy of the config used
  latest/              model.zip, vecnormalize.pkl, state.json   (resume point)
  best/                the same, for the best fixed-seed eval success
  checkpoints/<steps>/ model.zip, vecnormalize.pkl every 1M steps
  tb/                  TensorBoard logs
  mlflow_run_id        with --mlflow only: the MLflow run a resume continues
```

## Track runs in MLflow

Optional, off by default (SPEC §9.13). `pip install -e "python[dev]"` includes it; `pip install -e "python[tracking]"` adds only what tracking needs.

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.train \
    --config configs/train/base.yaml --run-id stage-a-002 --mlflow --max-minutes 60
PYTHONPATH=python .venv/bin/python -m ninelives.train \
    --config configs/train/base.yaml --run-id stage-a-002 --mlflow --resume --max-minutes 60
```

- `--mlflow` alone uses `mlruns/` in the repo; `--mlflow <dir>` uses another folder. From a temporary git worktree give a folder outside it, or the store is deleted with the worktree. Do not move the folder later: it holds absolute artifact paths. The folder path must not contain `?` or `%`.
- Pass the flag, with the same folder, on every resume. A chunk resumed without it is missing from the MLflow run. A run started without it cannot be tracked later.
- Each run holds the settings of its first start as params, the logged metrics, `wall_seconds`, and as artifacts `starts/<steps>-<UTC time>/` (config files and settings of each start), `policy/` (JSON and ONNX) and `eval/` (one report per stage, on the validation seeds).
- The policy and reports are made when training ends, including by `--max-minutes` or Ctrl-C, and add the time of one eval per stage. A chunk that fails adds none; files from earlier chunks stay, and the `exported_checkpoint` tag is there only if the latest chunk saved them. A second Ctrl-C during them marks the run `KILLED`.
- A process that is killed outright cannot record its end, so its run stays `RUNNING`.

To browse the runs, on this machine only:

```bash
MLFLOW_DISABLE_TELEMETRY=true .venv/bin/mlflow ui --backend-store-uri sqlite:///mlruns/mlflow.db
```

Then open http://127.0.0.1:5000.

### Register and promote a champion

`train --mlflow` registers the policy it saves as a version of `ninelives-policy` (SPEC §9.13.1). To register a run's checkpoint yourself (give `--out`, or `models/policy.json` is overwritten):

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.export --run runs/<name> \
    --out runs/<name>/policy.json --mlflow
```

Score the candidate and the policy to beat in the same way, one eval per stage and mode, each side in its own folder. Before the first promotion the policy to beat is `models/policy.json`; after it, the champion's `mlruns/models/<policy_hash>/policy.json` (the version's source).

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.eval --controller ai --stage A --mode realistic \
    --episodes 1000 --seed 0 --policy runs/<name>/policy.json --out runs/<name>/eval
PYTHONPATH=python .venv/bin/python -m ninelives.eval --controller ai --stage A --mode realistic \
    --episodes 1000 --seed 0 --policy models/policy.json --out runs/<name>/eval-best
PYTHONPATH=python .venv/bin/python -m ninelives.promote \
    --report runs/<name>/eval/*.json --best runs/<name>/eval-best/*.json --margin 1
```

The `1` is an example: `--margin` has no default. The rule keeps a candidate whose mean success rate over the cells is at least that many points higher and which loses no more than 1 point in any cell. If it passes, the version gets the alias `champion`; otherwise the command says why, exits non-zero and changes nothing. Use `--mlflow <dir>` on both commands for another store.

The eval reports saved with a training run are on the validation seeds, under its `eval/` artifacts; they can be used if the other side is scored with the same settings. Reports made under other physics or controller settings are refused, so score both sides again after such a change.

## Watch it learn

```bash
.venv/bin/tensorboard --logdir runs
```

Useful scalars: `curriculum/level`, `curriculum/success_rate`, `episode/success`, `episode/crash`, `episode/saves`, `episode/air_used_kg` and `eval/success_rate` (fixed seeds at the hardest level), plus SB3's `time/fps`. On the M1 Pro (8 cores) a 64-env run does about 28k steps/s.

Scores alone can hide reward hacking: a policy can stop crashing by hovering until the time limit. Before trusting a run, watch its episodes (the browser replay arrives in M6).

## Measure training speed

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.measure_speed --cars 64 1024 4096
```

For each number of cars this trains with `configs/train/base.yaml` (only the number of cars changed) in a fresh process, three times, and writes steps per second, peak memory and machine details to `results/training_speed.json`. It exits with an error if the repeats of one car count differ by more than 10% of their median. A step is one 60 Hz control step of one car.

Timed: whole updates (rollout and PPO optimisation), at least 1,000,000 steps per repeat, after one warm-up update. Not timed: start-up, evals and checkpoint saves. Run it from a clean commit, plugged in, with nothing else busy. `--help` lists the options.

To compare two versions, keep the first report and pass it to the second run: `--before old.json --out both.json` writes `{"before": ..., "after": ...}`. It refuses a report with other car counts, config, seed, PPO settings or `--min-steps`.

## Measure the update's thread count

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.measure_update --cars 4096 --threads 1 2 4 8
```

This measures training as `measure_speed` does, with torch's default thread count ("before") and each count in `--threads`, at least three times each, and writes `results/update_speed.json`: every repeat's update time, steps per second and a hash of the learned policy, and for each count the median update time, its spread (max − min) and the median steps per second. `chosen_torch_threads` is the count whose median update beats the default's by more than the larger of the two spreads without lowering median steps per second, or null. The command changes no training setting. At 4096 cars the five counts take about half an hour. Run it from a clean commit, plugged in, with nothing else busy.

## Many cars

Set `ppo.n_envs` in the training config, up to 4,096. `NineLivesVecEnv` splits the cars into one block per performance core (on macOS; elsewhere one per logical core), with block sizes differing by at most one. The results do not depend on the split. macOS offers no hard pinning, so the system still decides which cores run the threads.

### How many cars

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.compare_cars --cars 64 512 4096 --minutes 2
```

This trains each number of cars (at least three seeds, the same for every count) for the same wall time, checkpoint evals included, then scores the policy of the last update that finished in time: success on the config's first stage at its hardest level, without randomization, over 1,000 episodes from seed 1,500,000. It writes `results/cars_by_score.json`. Another count replaces the config's `ppo.n_envs` only if its median success beats the default's by more than the larger of the two spreads (max − min).

Result (Apple M1 Pro, 2 minutes per run):

| Cars | Median success on Stage A | Spread | Updates finished |
|---:|---:|---:|---:|
| 64 | 59.7% | 6.1 points | 108 to 109 |
| 512 | 35.6% | 2.4 points | 16 to 17 |
| 4,096 | 21.3% | 2.3 points | 2 |

The default stays at 64. The comparison covers short runs on Stage A only, with `n_steps` fixed at 512, so more cars means fewer updates. It does not show which count does best over a long run or with other PPO settings.

## Profile a training round

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.profile_round --cars 4096
```

This trains three rounds (a round is one rollout and the PPO update after it) with `configs/train/base.yaml`: a warm-up, a round under `cProfile` and a round without it. It writes the split between simulation, network, Python and waiting to `results/training_profile.json`, and the profile it was computed from to `results/training_profile.prof`:

```bash
python3 -m pstats results/training_profile.prof   # then: sort tottime, stats 20
```

Run it from a clean commit, plugged in, with nothing else busy. Report: docs/research/training-profile.md.

## After a run

Log every run or chunk in `docs/EXPERIMENTS.md`: date, config, seed, steps, wall time, success per stage, and notes.

## Export to ONNX

`policy.json` is what the game loads. To run a policy in an ONNX runtime, convert it (SPEC §9.12). The committed policy needs no checkpoint and is only read:

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.export --onnx runs/policy.onnx
```

`--policy <file>.json` converts another policy file. To export a run's checkpoint to both formats at once, give `--out` as well, because `--out` defaults to `models/policy.json`:

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.export --run runs/<name> \
    --out runs/<name>/policy.json --onnx runs/<name>/policy.onnx
```

The packages come with `pip install -e "python[dev]"`.

### Compare ONNX with Rust

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.onnx_parity
```

This converts `models/policy.json` in memory and writes `results/onnx_parity.json` (`--out` picks another file): the largest and mean absolute difference between ONNX Runtime's actions and the Rust forward pass's over 10,000 observations, the median ONNX Runtime time per batch of 100 (CPU provider, after one untimed batch), the machine and the usual provenance fields. No Rust time is measured, because the Python call into Rust also parses the policy file.

The observations are recorded, not made up: 50 simulated cars flown for 200 control steps each by the Rust forward pass alone (no PD, no Hybrid gate), on all stages at their hardest levels with equal weights and domain randomization, from seed 0. The differences repeat on the same machine; the times depend on what else it is doing, so the file records the load average at the start.

## Experiment records

`ninelives.trial_log` keeps one record per experiment in a JSON Lines file (one JSON object per line). It needs only the standard library. The caller chooses the path; `ninelives.run_trial` writes `results/trials.jsonl`.

### Running one experiment

```bash
python -m ninelives.run_trial --baseline --minutes 2
python -m ninelives.run_trial --set ppo.learning_rate=1.0e-4 --minutes 2 --margin 1
```

`--set section.key=value` (the value is read as YAML) changes one setting in a copy of the config; the file itself is only read. The copy trains for `--minutes` of wall time, the policy of the last update finished in time is scored on every stage of the config, with its controller, on seeds from 1,500,000 (`--episodes`, default 1,000 per stage), and `keep_rule.py` compares the scores with the best so far using `--margin` points. The best is the latest `kept` record whose `config` and `seeds` equal those of the unchanged config run with the same options. `--baseline` trains the unchanged config and logs it as `kept`, so there is a first best; `--set` refuses to start without one. `--config` defaults to `configs/train/base.yaml` and `--log` to `results/trials.jsonl`.

The record's `config` holds the changed YAML (`train`), `minutes`, `episodes`, `controller`, `physics_hash` and `controller_config_hash`; `seeds` holds `train` and `eval_first_seed`. A kept change is not written to the config: its scores become the best only once the config contains the change.

Refused before training: a change that alters no setting (such as a misspelled name), a change of `seed`, `mode` or `stages`, residual or non-`tanh` configs, and a log that cannot be read or appended to. Broken log lines are skipped with a warning. A run that ends early or finishes no update in time exits non-zero and adds no record.

Limits:

- One training seed is noisy (the 64-car runs in `results/cars_by_score.json` differ by 6.1 points on Stage A), so `kept` is not a confirmed improvement.
- Training is limited by wall time, so other load on the machine changes the scores.
- The hashes do not cover `scenarios.toml` or `reward.toml`: run a new baseline after changing either.

### The record

| Field | Meaning |
|---|---|
| `format` | format version, now 2; added by the writer |
| `change` | what was tried, in words |
| `config` | the settings the trial ran with (an object) |
| `seeds` | named whole-number seeds (an object, not empty) |
| `started_utc` | start time, ISO 8601 in UTC |
| `wall_seconds` | how long the trial took |
| `scores` | cell name, such as `A_realistic`, to the `summary` of that `ninelives.eval` report (numbers or null) |
| `decision` | `kept` or `reverted` |
| `mlflow_run_id` | the MLflow run holding the trial's settings, scores and files, or null if it was not tracked |

An example line with made-up values, not a result:

```json
{"format": 2, "change": "example: lower the learning rate", "config": {"ppo": {"learning_rate": 0.0001}}, "seeds": {"train": 1, "eval_first_seed": 1000000}, "started_utc": "2000-01-01T00:00:00+00:00", "wall_seconds": 12.5, "scores": {"A_realistic": {"success_rate": 0.5, "episodes": 2}}, "decision": "kept", "mlflow_run_id": null}
```

`append_record(path, record)` checks the record, then adds one line without rewriting earlier ones. If a killed process left a half line, the next record starts on a new line. Only one process may append to a file at a time. `read_records(path)` returns `records` and `broken`; each broken line has its line number, the reason and its text. A reader running during an append may see the last line as broken until the write finishes.

## Progress file

The crowd view (`web/crowd.html`) shows training progress beside the cars, from one file: `web/public/crowd/progress.json`, served as `crowd/progress.json` and read once when the page loads. **Nothing writes this file yet.** The committed one is made-up sample data.

```json
{
  "format": "ninelives-progress",
  "version": 1,
  "sample": true,
  "iteration": 40,
  "steps_per_second": 1000,
  "scores": [{ "iteration": 0, "success_rate": 0.1 }],
  "best_trial": { "change": "Example change", "success_rate": 0.5 }
}
```

| Field | Meaning |
|---|---|
| `format` | `"ninelives-progress"` |
| `version` | format version, now 1 |
| `sample` | `true` for made-up data: the panel then says "Sample data, not a training run". `false` only for figures from a real run |
| `iteration` | finished training rounds (one rollout and the PPO update after it); a whole number, 0 or more |
| `steps_per_second` | 60 Hz control steps per second summed over all cars, as `ninelives.measure_speed` counts them; above 0 |
| `scores` | the curve: objects with `iteration` (whole, 0 or more) and `success_rate` (0 to 1), in rising iteration order. `success_rate` is the unweighted mean over the eval cells, the same cells at every point |
| `best_trial` | the kept trial (see "Experiment records") with the highest mean `success_rate`: its `change` text and that rate; `null` while no trial is kept |

The panel shows what it can:

- No file: "No progress file found."
- Not complete JSON, another `format` or `version`, or no true/false `sample`: "The progress file could not be read." with the reason, and no figures. The same if the server answers with an error.
- A missing or invalid `iteration`, `steps_per_second`, `scores` or `best_trial`: "Not recorded" in its place; the other fields still show.
- Invalid or out-of-order score points are left out, and the panel says how many. With none left: "No scores yet".

## The hover-hack experiment

SPEC 9.11: the same Stage A, Arcade run with a broken and with the fixed reward (about 10 to 13 minutes each at 12 M steps), then a report.

```bash
cd ~/Developer   # not under an iCloud Desktop (see above)
python -m ninelives.train --config <repo>/configs/train/hover-broken.yaml --run-id hover-broken
python -m ninelives.train --config <repo>/configs/train/hover-fixed.yaml  --run-id hover-fixed
python -m ninelives.hover_experiment --broken runs/hover-broken --fixed runs/hover-fixed \
    --out results/hover_hack.json --svg docs/images/hover-hack.svg
```

The broken reward is `survival_bonus: 0.1` in the YAML (Python-only, `NineLivesVecEnv`) plus `reward_overrides: {airborne: 0}`. Results: docs/EXPERIMENTS.md, 2026-11-03.

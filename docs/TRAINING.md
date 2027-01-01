# Training guide

How to train, resume and inspect the Nine Lives policy on your own machine (ADR-003, BUILD-PLAN §5.3). Training runs on the CPU; checkpoints stay in `runs/` (gitignored) on that machine.

**Which engine:** training runs on Rapier unless the config says `simulator: mujoco`. MuJoCo will take over ([ADR-004](adr/004-mujoco-simulator-in-cpp.md)). It flies stages A to F and takes `randomize: true`, wind included. Today it refuses residual control, `controller: hybrid` and `play_moments`. To build it, see the MuJoCo commands in [CONTRIBUTING.md](../CONTRIBUTING.md#commands). The training speeds and car-count results in this guide came from Rapier.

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
  faults/              only after a simulator fault: one file per broken car and its settings
```

`runs/lists/<list name>/` holds a [run list](#train-a-list-of-runs)'s manifest. A checkpoint is written beside the old one and then swapped in, so a process killed during a save leaves a whole `latest/`.

## Long runs

These commands train on MuJoCo, so they need the C++ module ([CONTRIBUTING.md](../CONTRIBUTING.md#commands)) on the path: `PYTHONPATH=python:build/cpp/python`.

### Train a list of runs

A list is a YAML file with any name. Each run has an `id` (a new folder name in `runs/`), a `config` (a training YAML, from the repo root, that trains on MuJoCo) and optionally `set`, as `train --set`:

```yaml
# night.yaml
runs:
  - id: night-refine
    config: configs/train/example.yaml
  - id: night-gamma
    config: configs/train/example.yaml
    set: [ppo.gamma=0.995]
```

```bash
PYTHONPATH=python:build/cpp/python .venv/bin/python -m ninelives.run_list --list night.yaml --max-minutes 480
```

The runs train one after another, each to its `total_steps`, tracked in MLflow. `--max-minutes` is the training time for the whole list; each run's last eval, export and MLflow reports come on top.

Before the first run, `runs/lists/night/manifest.json` records each run's id, the hash of its final settings, the commit, times and state; the settings themselves are saved beside it and the runs train from them. The manifest, the runs and `mlruns/` are always in the main checkout, so the command can be started from any worktree.

### Retry

Run the same command again, after a stop, a crash, a power cut or a failed run. Finished runs are skipped. A partial or failed run resumes from its `latest/`, or starts again if it was stopped before its first checkpoint. A run that fails does not stop the ones after it; the command then exits with code 1.

It refuses to go on, naming what changed, if the list's runs, a run's `config` or `set`, or any final setting (a preset, `base.yaml`, a TOML file) differs from the manifest. Put it back, or start a list with another file name and new run ids. A different commit only warns, and each start's commit is recorded.

### A broken car

MuJoCo can lose one car's state (a bad position, velocity, acceleration or control, or full contact memory). In training, that car's episode ends with no reward from the step, the car is reset and the other cars fly on unchanged. The episode counts for no curriculum stage and no success or crash average; TensorBoard counts faults in `episode/sim_faults`.

Each fault is saved in `runs/<id>/faults/<steps>-<car>.json`: the episode's seed, stage, level and actions, MuJoCo's warning, and the hashes of the settings (saved beside it), physics, controller and car model. This flies it again, and exits with 0 if the car breaks the same way on the same step:

```bash
PYTHONPATH=python:build/cpp/python .venv/bin/python -m ninelives.replay_fault runs/<id>/faults/<steps>-<car>.json
```

Training stops once more than `max_fault_share` of the ended episodes broke (`configs/train/base.yaml`, `run.max_fault_share` in a setup; 0.001 is 1 in 1,000, our choice). A single fault never stops a run, however few episodes have ended. `latest/` stays as last saved. In a run list the run is marked `failed`, and a retry resumes it from there. A retry starts from the same checkpoint with the same seed, so it will probably stop again if the limit was passed before the next checkpoint: replay the saved faults first.

In an eval, a broken car's row has `simulator_fault: true` and the summary counts it in `simulator_faults`. It is never a success or a crash, but stays among the episodes, so it lowers `success_rate`. Commands that publish scores (`ninelives.flight_check`, `ninelives.robustness_sweep`, `ninelives.outside_force_sweep` and `ninelives.measure_reported_car`) stop on one and write nothing, and `ninelives.run_tables` refuses the report.

### Back up and restore

The backup folder is yours to choose: a USB drive will do. Name it in `backup.toml` in the main checkout's `runs/` (ignored by git), as a folder that exists:

```toml
folder = "/Volumes/MyDrive/ninelives"
```

Until then nothing is copied. Folders that iCloud or a cloud drive may sync (`~/Library/Mobile Documents`, `~/Library/CloudStorage`, `~/Desktop`, `~/Documents`) and network drives are refused, and a folder on the same disk as `runs/` gets a warning, since it is lost with that disk. Stop training first; a file that changes during the copy fails the backup.

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.backup save
```

This copies the main checkout's `runs/` and `mlruns/` into a new `ninelives-<time>/` in that folder (`mlruns/` exists only once a run is tracked in MLflow; without it the backup holds `runs/` alone), takes `mlflow.db` with SQLite's backup call, writes `SHA256SUMS` and reads the whole copy back against it. Source files and older backups are never deleted, so clear old backups off the drive yourself. Eject the drive before you unplug it: a format without a full flush, such as exFAT, may still hold part of the copy in the drive's cache.

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.backup restore /Volumes/MyDrive/ninelives/ninelives-<time>
```

A restore first checks every file against its checksum and stops at a damaged one. It puts the files back where they came from (recorded in `backup.json`) and never overwrites: a file that is already there and the same is left, and if any differs, nothing is copied. Then [retry](#retry) the list, or resume a run with `train --resume`.

`mlflow.db` holds full paths, so `mlruns/` must go back to the folder it came from, on a new disk too. `--to <folder>` restores elsewhere, to read the files; MLflow will not find its artifacts there.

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

A run that trains on [shared moments](#train-on-shared-moments), or warm-starts from one that did, is recorded as such on the registered version. `promote` then requires the `play` cell on both sides. A version with no record either way needs the `play` cell or `--no-play`, which states that it did not train on moments. That is a version registered before this was recorded, or one whose run warm-started (`--init-from`) from a checkpoint outside a run folder (one with `config.yaml`), for example a copied one, and did not train on moments itself.

The `1` is an example: `--margin` has no default. The rule keeps a candidate whose mean success rate over the cells is at least that many points higher and which loses no more than 1 point in any cell. If it passes, the version gets the alias `champion`; otherwise the command says why, exits non-zero and changes nothing. Use `--mlflow <dir>` on both commands for another store.

The eval reports saved with a training run are on the validation seeds, under its `eval/` artifacts; they can be used if the other side is scored with the same settings. Reports made under other physics or controller settings are refused, so score both sides again after such a change.

Two MuJoCo reports must also carry the same physics fingerprint ([CONTRIBUTING.md](../CONTRIBUTING.md#checking-that-the-physics-did-not-move)). `promote` refuses them if the fingerprint differs (it names the flights that changed), if either report has none, as every report made before the fingerprint does, or if they were made on different platforms, such as a Mac and Linux. Old reports are not rescored: score the policy to beat again into a new folder, on the same machine as the candidate.

## Train on shared moments

Players who agree send the moment their car was knocked off balance to the sharing server ([contract](contracts/play-moments.md)). This is the owner's whole routine, in order. Nothing in it replaces `models/policy.json`; that is your decision at the end.

### 1. Pull

```bash
read -rs MOMENTS_TOKEN && export MOMENTS_TOKEN   # paste the token; it stays out of shell history
PYTHONPATH=python .venv/bin/python -m ninelives.pull_moments --url https://<your site>
```

The moments go to `data/play_moments.jsonl` (ignored by git; `--out` picks another file), and the command says how many are new. It needs https (plain http for localhost only), does not follow redirects, and keeps the old file if the download is empty, cut off or has a bad line. A moment captured under other physics is a bad line: after a physics change, the server's old moments must be removed before a pull succeeds.

One moment in five, chosen by its id, is held out: training never starts from it, and only step 3's `play` cell flies it.

### 2. Train

Copy the config the shipped policy was trained with (here `configs/train/flight-r5.yaml`) and add:

```yaml
play_moments:
  file: data/play_moments.jsonl   # from the repo root, or a full path
  share: 0.1                      # 1 sim episode in 10 starts from a training moment
```

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.train --config configs/train/<your copy>.yaml \
    --init-from runs/flight-r5/best --run-id play-001 --mlflow --max-minutes 210
```

`share` is a share of sim episodes, not of what the policy sees. Under the Hybrid gate the policy gets only the episodes where the gate hands it the car; PD flies the others alone, so a moment PD saves by itself never reaches the policy.

Each episode decides from its own seed whether to start from a moment, and which one. Such an episode runs under Stage A's goal and time limit, in the moment's mode, without randomization, and counts for no curriculum stage; TensorBoard shows it as `episode/play/success`. Under the Hybrid gate, the hidden PD is the config's mode's, as in every training episode. The run keeps the file's hash and count in `runs/<id>/play_moments.jsonl` and in MLflow, never the moments.

The share is a starting guess, not a measured value.

### 3. Evaluate

Score the candidate and the policy to beat in the same way: every stage and mode, then `play`. Seeds from 2,000,000 are validation seeds that training did not use to pick its checkpoint. The `play` cell needs at least 20 held-out moments (about 100 shared ones); with fewer, `eval_play` says how many there are and the routine stops here, because a candidate trained on moments cannot be promoted without that cell.

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.export --run runs/play-001 \
    --out runs/play-001/policy.json --mlflow

score() {   # score <policy file> <folder>; stops at the first eval that fails
    # play first: it is quick, and refuses at once if there are too few held-out moments.
    PYTHONPATH=python .venv/bin/python -m ninelives.eval_play --controller hybrid \
        --policy "$1" --out "$2" || return 1
    for stage in A B C D E F; do
        for mode in realistic arcade; do
            PYTHONPATH=python .venv/bin/python -m ninelives.eval --controller hybrid \
                --stage $stage --mode $mode --episodes 1000 --seed 2000000 \
                --policy "$1" --out "$2" || return 1
        done
    done
}
score runs/play-001/policy.json runs/play-001/eval &&
    score models/policy.json runs/play-001/eval-best
```

Before the first promotion the policy to beat is `models/policy.json`; after it, the champion's (see "Register and promote a champion"). Do not pull between the two `score` calls: both sides must fly the same moments file.

### 4. Read the report

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.promote \
    --report runs/play-001/eval/*.json --best runs/play-001/eval-best/*.json --margin 1
```

`promote` refuses cells that were not scored the same way, including a `play` cell from another moments file. It keeps the candidate only if the mean over all cells, `play` among them, gains the margin and no cell loses more than 1 point. The `play` cell has few episodes: at the minimum of 20 held-out moments, one moment is 5 points. Check `episodes` in `eval_hybrid_play.json` before trusting a change there.

A replay starts where the player was knocked off balance, with the valves closed and no driver input. It is not a copy of the player's crash, and a gain on `play` does not show that players crash less.

### 5. Decide

If the candidate passed and its episodes look right in the replay, copy `runs/play-001/policy.json` over `models/policy.json`, and log the run in [`EXPERIMENTS.md`](EXPERIMENTS.md). Otherwise change nothing.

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

`--set name=value` (the value is read as YAML) changes one setting of the config, which may name every value or be made of parts (`training-setup.md`); no file is changed. The changed settings train for `--minutes` of wall time, the policy of the last update finished in time is scored on every stage of the config, with its controller and on its `simulator`, on seeds from 1,500,000 (`--episodes`, default 1,000 per stage), and `keep_rule.py` compares the scores with the best so far using `--margin` points. The best is the latest `kept` record whose `config` and `seeds` equal those of the unchanged config run with the same options. `--baseline` trains the unchanged config and logs it as `kept`, so there is a first best; `--set` refuses to start without one. `--config` defaults to `configs/train/base.yaml` and `--log` to `results/trials.jsonl`.

The record's `config` holds the file's YAML (`train`, with the change applied if the file names every value), the hash of the full settings (`settings_hash`, saved as `trial_settings/<hash>.yaml` beside the log), `minutes`, `episodes`, `controller`, `physics_hash` and `controller_config_hash` (with `simulator: mujoco` also `simulator`, `mujoco_version` and `car_model_hash`); `seeds` holds `train` and `eval_first_seed`. A kept change is not written to the config: its scores become the best only once the config contains the change.

Refused before training: an unknown name, a change that alters no setting, a second `--set`, a change of `seed`, `mode`, `stages` or `simulator` or of any other world setting, residual or non-`tanh` configs, and a log that cannot be read or appended to. Broken log lines are skipped with a warning. A run that ends early or finishes no update in time exits non-zero and adds no record.

Limits:

- One training seed is noisy (the 64-car runs in `results/cars_by_score.json` differ by 6.1 points on Stage A), so `kept` is not a confirmed improvement.
- Training is limited by wall time, so other load on the machine changes the scores.
- A change to `scenarios.toml`, `reward.toml` or a preset changes `settings_hash`, so it needs a new baseline; so does every record logged without one.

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

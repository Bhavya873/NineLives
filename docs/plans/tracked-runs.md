# Plan: six tracked training runs in one night

> **Note, 2026-12-30: replaced by MuJoCo training. Do not run this plan.** It was never started and it uses the old Rapier physics ([ADR-004](../adr/004-mujoco-simulator-in-cpp.md)). MuJoCo training cannot yet do these runs, which use the Hybrid on Stages A, D, E and F.

Six fresh runs of the Hybrid's policy, tracked in MLflow, then one evaluation on unused seeds. **Nothing here has been started.** Only the speed measurement and timing evaluations below were run.

- [ ] **Approved by Bhavya**, including the margin of 0.5 points.

## What to expect

These runs may well not beat the current policy, r5. r5 was warm-started from R4 (100M steps) and trained further; each run here starts fresh and has 12M steps, because that is what fits in one night. No checkpoint to warm-start from was found on this Mac. The night shows how much a seed, the learning rate, gamma and the Stage F weight move a short run, and it exercises tracking, registration and promotion on real runs.

## The runs

Every config is `configs/train/<run>.yaml`. `tracked-base` is `flight-r4.yaml` (the last fresh-start config) with 12M steps in place of 100M: Hybrid, stages A, D, E and F, 64 cars, learning rate 3e-4, gamma 0.99, seed 0.

| Run | Differs from `tracked-base` in | Steps | Expected time | Cap |
|---|---|---:|---:|---:|
| `tracked-base` | nothing | 12M | 36 min | 39 min |
| `tracked-seed1` | `seed: 1` | 12M | 36 min | 39 min |
| `tracked-seed2` | `seed: 2` | 12M | 36 min | 39 min |
| `tracked-lr` | `ppo.learning_rate: 1.0e-4` | 12M | 36 min | 39 min |
| `tracked-gamma` | `ppo.gamma: 0.995` | 12M | 36 min | 39 min |
| `tracked-stage-f` | `curriculum.stage_weights.F: 0.6` | 12M | 36 min | 39 min |

The three seeds show the spread from chance alone. A setting change means something only if it moves the result by more than that spread.

## Time

### Measured on this Mac (M1 Pro, 2026-12-29)

| What | How | Result |
|---|---|---|
| Training speed | `measure_speed --config configs/train/tracked-base.yaml --cars 64`, three repeats of at least 1M steps (`results/tracked_runs_speed.json`) | 5,869 steps/s median, 1.7% spread |
| Evaluation, 12 cells of 1,000 episodes | `ninelives.eval --controller hybrid`, `models/policy.json`, seeds 1,500,000+ | 28 s |
| Checkpoint eval, 4 stages of 200 episodes | the same command | 5 s |

The two evaluation timings were read off the terminal and not saved to a file. The time budget below does not use them.

The Mac was busy with other jobs: the load average was about 19 when the speed measurement started. Past runs reached about 11,400 steps/s (R3) on it, so an idle night should be faster. The plan uses the slower, measured figure. The speed was measured at commit `cc7189f`, when the configs said 24M steps; the step count does not change the work per step.

The speed is for a fresh policy. It can fall as the policy changes (`flight-pilot` went from 11.8k to 6.5k steps/s), which is what the cap is for.

**The cap leaves little room.** With about 1 minute of the 39 spent on checkpoints, a run reaches 12M steps only if it averages at least 5,263 steps/s, about 10% below the measured speed. If every run slows more than that, every run is capped and nothing can be promoted.

### Per run

| Part | Time |
|---|---:|
| Training: 12,000,000 ÷ 5,869 steps/s | 34.1 min |
| 6 checkpoint evals and saves, allowing 10 s each | 1 min |
| After training: export, 4 evals, registration (allowance) | 1 min |
| **Expected** | **36 min** |

`--max-minutes 39` covers training and checkpoints, not the step after training.

### In total

| Part | Expected | Worst case |
|---|---:|---:|
| Six runs | 217 min | 6 × (39 + 1) = 240 min |
| Evaluation: 13 sets of 12 cells | 20 min | 25 min |
| **Total** | **237 min (3 h 57 min)** | **265 min (4 h 25 min)** |

The limit is 270 min (4.5 h). The expected evaluation time allows 94 s per set, the slower pace of the 2026-11-10 entry in `../EXPERIMENTS.md` (78 s for 10 cells), not the 28 s measured today.

## Evaluation seeds

**Seeds 5,000,000 to 5,000,999**, 1,000 per scenario: the same block for each of Stages A to F, in Realistic (limited air) and Arcade (unlimited air). That is 12 cells.

Why they are unseen:

| Use of seeds | Seeds | Reaches 5,000,000? |
|---|---|---|
| Choosing `best/` during a run | 1,000,000 to 1,000,199 | No |
| Stage promotion evals | would be one 200-seed block per checkpoint, from 1,000,400 to 1,001,599. None run: all stages start unlocked at their hardest level | No |
| Choosing the night's candidate (below) | 1,500,000 to 1,500,999 | No |
| PD tuning | `tune_pd.py` refuses 3,000,000 and up | No |
| Earlier evals, including r5's promotion | blocks starting at 0, 1,000,000, 1,500,000, 3,000,000 and 4,000,000 | No |

A search of the code, configs, docs and results found no earlier use of the block.

**Training episodes** draw 64-bit seeds from each car's own ChaCha8 stream (`crates/nl-py/src/env_slot.rs`), so an overlap is not impossible, only very unlikely. Even if each run drew a billion episode seeds, far above its 12M training steps, the chance that any of the six billion lands in the block is about 6 × 10⁹ × 1,000 ÷ 2⁶⁴ = 3 × 10⁻⁷.

The block is used once. After this night it is spent.

## Promotion

- **Current best:** r5, `models/policy.json` (`policy_hash` `5c325d425e7b3f90`). Its latest report is [`results/flight-r5_2026-11/seeds_4000000/r5.json`](../../results/flight-r5_2026-11/seeds_4000000/r5.json): widened 12-cell mean 91.28%. That file is in a compact form `promote` cannot read, and its seeds differ, so r5 is scored again tonight.
- **The reports `promote` compares against:** `runs/tracked-eval/final/r5/eval_hybrid_<stage>_<mode>.json`, stages A to F, modes `realistic` and `arcade` (12 files), made during the night, before promotion.
- **Margin: 0.5 points** (needs Bhavya's OK; `promote` has no default). The rule also refuses a candidate that loses more than 1 point in any cell.

Where 0.5 comes from: a cell with success rate p over 1,000 episodes has a standard error of √(p(1−p)/1000). Combining r5's 12 cells on seeds 4,000,000+ as independent, √(Σ p(1−p)/1000) ÷ 12, gives 0.24 points for one 12-cell mean and 0.34 points for the difference of two. Scoring both on the same seeds should make the difference less noisy than that. So 0.5 points is about 1.5 standard errors. For scale, r5 beat R4 by 0.38 to 0.74 points.

The 1-point cell limit is tight for Stage F: at p = 0.66 one cell's standard error is 1.5 points. A candidate close to r5 can be refused by chance.

## How to run it (after approval)

Run from the main checkout after this branch is merged, **not from a night worktree**: `runs/` and `mlruns/` are deleted with a worktree. Keep the Mac plugged in, close other heavy programs, and run one thing at a time. Do not commit to that checkout during the night.

### 1. Prepare

If `.venv` is missing, create it first (`../TRAINING.md`). `git status` must print nothing.

```bash
.venv/bin/pip install -e "python[dev]"
VIRTUAL_ENV=$PWD/.venv .venv/bin/maturin develop --release -m crates/nl-py/Cargo.toml
git status --short
```

### 2. Train, one run after another

```bash
for run in tracked-base tracked-seed1 tracked-seed2 tracked-lr tracked-gamma tracked-stage-f; do
  PYTHONPATH=python caffeinate -is .venv/bin/python -m ninelives.train \
    --config configs/train/$run.yaml --run-id $run --mlflow --max-minutes 39 \
    || echo "FAILED: $run"
done
```

### 3. Choose one candidate on the validation seeds

The candidate is fixed here, before the new seeds are touched, so the best of six is not picked on the test. `score` takes a policy file, a first seed and an output folder.

```bash
score() {
  for stage in A B C D E F; do
    for mode in realistic arcade; do
      PYTHONPATH=python .venv/bin/python -m ninelives.eval --controller hybrid \
        --stage $stage --mode $mode --episodes 1000 --seed $2 --policy $1 --out $3 \
        > /dev/null || return 1
    done
  done
}

for run in tracked-base tracked-seed1 tracked-seed2 tracked-lr tracked-gamma tracked-stage-f; do
  PYTHONPATH=python .venv/bin/python -m ninelives.export --run runs/$run \
    --out runs/tracked-eval/$run.json --mlflow || { echo "no policy: $run"; continue; }
  score runs/tracked-eval/$run.json 1500000 runs/tracked-eval/validation/$run \
    || echo "FAILED: $run"
done

python3 - <<'EOF'
import json
from pathlib import Path

for folder in sorted(Path("runs/tracked-eval/validation").iterdir()):
    rates = [json.loads(p.read_text())["summary"]["success_rate"] for p in folder.glob("*.json")]
    state = Path("runs", folder.name, "latest", "state.json")
    steps = json.loads(state.read_text())["steps"]
    if len(rates) == 12:
        print(f"{100 * sum(rates) / 12:.2f}  {folder.name}  {steps} steps")
    else:
        print(f"incomplete ({len(rates)} of 12 cells)  {folder.name}")
EOF
```

The candidate is the run with the highest mean that ran its full 12M steps; on a tie, the one listed first in the table above.

### 4. Score on the new seeds, then promote only the candidate

Put the run chosen in step 3 after `candidate=`. Left empty, as when no run reached 12M steps, the `promote` command stops with an error.

```bash
score models/policy.json 5000000 runs/tracked-eval/final/r5 || echo "FAILED: r5"
for run in tracked-base tracked-seed1 tracked-seed2 tracked-lr tracked-gamma tracked-stage-f; do
  [ -f runs/tracked-eval/$run.json ] || continue
  score runs/tracked-eval/$run.json 5000000 runs/tracked-eval/final/$run || echo "FAILED: $run"
done

candidate=
PYTHONPATH=python .venv/bin/python -m ninelives.promote \
  --report runs/tracked-eval/final/${candidate:?set it from step 3}/*.json \
  --best runs/tracked-eval/final/r5/*.json --margin 0.5
```

The other five are scored to show what each change did. They are never promoted on these seeds. A refusal from `promote` is a normal result: it says why and changes nothing. Promotion sets the `champion` alias in MLflow; it does not change `models/policy.json`.

## If something goes wrong

| Case | What to do |
|---|---|
| A run fails | The loop goes on to the next. MLflow marks it `FAILED` with the error. Do not resume or restart it during the night; report it. |
| A run hits its 39-minute cap | It saves and is tagged `stopped_early`. It is scored and reported with its step count, but it cannot be the candidate, and its difference from the others is not a one-setting comparison. |
| No run reaches 12M steps | Promote nothing. |
| An evaluation command fails | Fix the cause and rerun that set with the same seeds and policy. Do not change the candidate. |

## Afterwards

Log each run and the evaluation in `../EXPERIMENTS.md` (date, config, seed, steps, wall time, results per stage), with the decision in `../DECISIONS.md` if anything was promoted. Watch the candidate in a replay or clip before trusting its score.

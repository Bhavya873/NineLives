# Where a training round's time goes

One round is one rollout and the PPO update after it: 4096 cars × 512 steps = 2,097,152 steps.

```bash
PYTHONPATH=python .venv/bin/python -m ninelives.profile_round --cars 4096
```

Run on 2026-12-28 at commit `607d86c` with `configs/train/base.yaml` (only the number of cars changed), on an Apple M1 Pro (8 logical cores, 16 GB, macOS 27.0, Python 3.12.11, torch 2.16.0 with 6 threads, Stable-Baselines3 2.9.2). Figures are from `results/training_profile.json`, computed from the saved profile `results/training_profile.prof`.

## Split of the profiled round (55.17 s)

| Part | Seconds | Share |
|---|---:|---:|
| Network (torch, SB3 policy code, `PPO.train`) | 42.35 | 76.8% |
| Python (everything else) | 7.41 | 13.4% |
| Simulation (`BatchedSim`) | 5.41 | 9.8% |
| Waiting (blocking calls on the main thread) | 0.00 | 0.0% |
| Unaccounted | 0.00 | 0.0% |

## Three largest costs

| Cost | Seconds | Share |
|---|---:|---:|
| 1. Network during the update | 40.15 | 72.8% |
| 2. Simulation (`BatchedSim`) | 5.41 | 9.8% |
| 3. Python: `_get_samples` in `stable_baselines3/common/buffers.py` | 4.03 | 7.3% |

**The largest Python cost is `_get_samples`** (`stable_baselines3/common/buffers.py`, line 508), which builds each minibatch of the update from the rollout buffer. Its time includes indexing the NumPy arrays, which is compiled code that the profiler does not list separately. The next is `_update_info_buffer` (`stable_baselines3/common/base_class.py`) at 0.73 s, 1.3%. Our own largest is `_on_step` in `ninelives/callbacks.py` at 0.34 s, 0.6%.

## Core use (round without the profiler)

CPU seconds / (wall seconds × 8 cores):

| Part | Wall seconds | Core use |
|---|---:|---:|
| Rollout | 8.83 | 64.9% |
| Update | 43.80 | 25.4% |

## What this suggests

The update is where the time is. Its network math already runs in torch's compiled code, so rewriting our Python would not touch it; its low core use makes how torch uses the cores the first thing to test. Among Python functions, only `_get_samples` looks worth moving to fast code. Both have since been measured: torch's thread count and moving `_get_samples` to Rust (below). The split and costs above are from before that move.

## Torch thread count: no gain

Run on 2026-12-29 at commit `be332ea`, same machine and config, 4096 cars, three repeats each, with `ninelives.measure_update` (docs/TRAINING.md). Figures are from `results/update_speed.json`.

| Torch threads | Median update (s) | Spread (s) | Median steps/s |
|---:|---:|---:|---:|
| 6 (default) | 43.45 | 2.55 | 39,932 |
| 1 | 62.10 | 0.28 | 28,545 |
| 2 | 46.69 | 0.66 | 37,195 |
| 4 | 42.83 | 0.41 | 40,614 |
| 8 | 48.33 | 0.59 | 36,278 |

Four threads was 0.62 s faster than the default at the median, less than the default's 2.55 s spread, so the default stays. 1, 2 and 8 threads were slower. All 15 runs learned bit-equal policy weights. The load average was 5.3 when the run started.

Only torch's intra-op thread count was varied. The next thing to test is inside the update: in the saved profile its largest torch operations by own time are the backward pass (`run_backward`, 13.94 s) and `torch.tanh` (9.55 s).

## `_get_samples` in Rust: kept

Run on 2026-12-30 before (`f1bcdc6`) and after (`ed43a29`) the change, same machine and config, three repeats each, with `ninelives.measure_speed --before`. Figures are from `results/training_speed_take_rows.json`. The row copy is now `take_rows` in `crates/nl-py`, called by `ninelives/rollout_buffer.py`; the shuffle stays in Stable-Baselines3.

| Cars | Median update before / after (s) | Larger spread (s) | Median steps/s before / after |
|---:|---:|---:|---:|
| 64 | 20.39 / 20.21 | 1.21 | 31,201 / 31,423 |
| 1,024 | 22.05 / 21.39 | 0.80 | 38,355 / 38,827 |
| 4,096 | 44.87 / 42.73 | 2.13 | 38,618 / 40,423 |

It was kept by the rule used for the thread counts, at 4,096 cars: the median update fell by more than the larger spread (2.14 s against 2.13 s) and median steps per second did not fall. The margin over the spread is very small. At 64 and 1,024 cars the differences are within the spread. At every car count all six runs, before and after, learned bit-equal policy weights. The 5-minute load average was higher when the second run started (12.2) than the first (7.3).

A run started before this change keeps Stable-Baselines3's buffer when resumed, because its checkpoint records the buffer class.

## Limits

- One profiled round, after one warm-up round.
- `cProfile` slows code that makes many small calls, which raises the Python share. The profiled round took 55.17 s and the next, unprofiled one 52.63 s. The median in `results/training_speed.json` is 40,107 steps/s at 4096 cars.
- Simulation includes Rust's array packing, episode restarts and the main thread's wait for Rust's workers. Waiting of 0.00 s does not mean the cores were busy; see core use.
- Spinning torch threads count as busy in core use.
- A C function's time counts for the Python function that called it.
- Python 3.12's `cProfile` records every thread, including TensorBoard's log writer.

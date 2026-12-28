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

The update is where the time is. Its network math already runs in torch's compiled code, so rewriting our Python would not touch it; its low core use makes how torch uses the cores the first thing to test. Among Python functions, only `_get_samples` looks worth moving to fast code. Neither change has been tried or measured.

## Limits

- One profiled round, after one warm-up round.
- `cProfile` slows code that makes many small calls, which raises the Python share. The profiled round took 55.17 s and the next, unprofiled one 52.63 s. The median in `results/training_speed.json` is 40,107 steps/s at 4096 cars.
- Simulation includes Rust's array packing, episode restarts and the main thread's wait for Rust's workers. Waiting of 0.00 s does not mean the cores were busy; see core use.
- Spinning torch threads count as busy in core use.
- A C function's time counts for the Python function that called it.
- Python 3.12's `cProfile` records every thread, including TensorBoard's log writer.

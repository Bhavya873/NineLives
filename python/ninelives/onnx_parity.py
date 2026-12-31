"""Compare the shipped policy in ONNX with the Rust forward pass, and time each batch.

Measures how closely the two agree (SPEC §9.12) and writes `results/onnx_parity.json`.

    python -m ninelives.onnx_parity

Needs the dev extra (`onnx`, `onnxruntime`).
"""

import argparse
import json
import statistics
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime

from ninelives.env import batched_sim
from ninelives.measure_speed import machine_details
from ninelives.onnx_policy import INPUT_NAME, OUTPUT_NAME, onnx_model
from ninelives.provenance import provenance
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives.sim_config import REPO_ROOT, load_sim_config
from ninelives.train_config import STAGE_NAMES
from ninelives_sim import policy_actions

DEFAULT_OUT = REPO_ROOT / "results" / "onnx_parity.json"
MODE = "realistic"
CARS = 50
STEPS_PER_CAR = 200
FIRST_SEED = 0
BATCH_SIZE = 100
PROVIDER = "CPUExecutionProvider"
# The largest difference from the Rust forward pass an exported policy may have (SPEC §9.12).
PARITY_TOLERANCE = 1e-4
HOW = (
    f"Recorded from {CARS} simulated cars over {STEPS_PER_CAR} control steps each, flown by "
    "the policy's Rust forward pass alone (no PD, no Hybrid gate), on a mix of all stages at "
    "their hardest levels with equal weights and domain randomization, which adds sensor "
    "noise and can change the air mode, so `mode` is only the starting preset."
)


def sim_config() -> str:
    """The sim the observations are flown in."""
    return load_sim_config(MODE, STAGE_NAMES[0], randomize=True)


def collect_observations(
    config: str,
    policy_json: str,
    simulator: str = "rapier",
    first_seed: int = FIRST_SEED,
    urdf: str | None = None,
) -> np.ndarray:
    """The `CARS × STEPS_PER_CAR` observations the policy acted on, in step order, from cars
    with the seeds `first_seed` onwards. `urdf` is MuJoCo's car model."""
    sim = batched_sim(simulator, CARS, config, first_seed, urdf=urdf)
    sim.set_stage_mix([(stage, 1.0, sim.level_count(stage) - 1) for stage in STAGE_NAMES])
    observations = sim.reset(np.arange(first_seed, first_seed + CARS, dtype=np.uint64))
    seen = []
    for _ in range(STEPS_PER_CAR):
        seen.append(observations)
        observations = sim.step(policy_actions(policy_json, observations))[0]
    return np.concatenate(seen)


def timed_onnx_actions(
    session: onnxruntime.InferenceSession, observations: np.ndarray
) -> tuple[np.ndarray, list[float]]:
    """ONNX Runtime's actions for `observations`, run `BATCH_SIZE` rows at a time, and the
    seconds each batch took. One untimed batch first, so no time includes the warm-up."""
    session.run([OUTPUT_NAME], {INPUT_NAME: observations[:BATCH_SIZE]})
    actions, seconds = [], []
    for first in range(0, len(observations), BATCH_SIZE):
        feed = {INPUT_NAME: observations[first : first + BATCH_SIZE]}
        start = time.perf_counter()
        outputs = session.run([OUTPUT_NAME], feed)
        seconds.append(time.perf_counter() - start)
        actions.append(outputs[0])
    return np.concatenate(actions), seconds


def action_differences(first: np.ndarray, second: np.ndarray) -> tuple[float, float]:
    """The largest and the mean absolute difference over all action values."""
    if first.shape != second.shape:
        raise ValueError(f"actions differ in shape: {first.shape} and {second.shape}")
    differences = np.abs(first.astype(np.float64) - second.astype(np.float64))
    return float(differences.max()), float(differences.mean())


def measure(policy_json: str) -> dict[str, Any]:
    """The parity report of the policy file text `policy_json`."""
    started = datetime.now(UTC).isoformat(timespec="seconds")
    machine = machine_details()
    config = sim_config()
    model = onnx_model(policy_json)
    session = onnxruntime.InferenceSession(model.SerializeToString(), providers=[PROVIDER])
    observations = collect_observations(config, policy_json)
    actions, seconds = timed_onnx_actions(session, observations)
    largest, mean = action_differences(actions, policy_actions(policy_json, observations))
    return {
        "note": (
            "Absolute differences between ONNX Runtime's actions and the Rust forward pass's "
            "over every action value. The batch time is ONNX Runtime only."
        ),
        "started_utc": started,
        **provenance(config, policy_json),
        "observations": {
            "count": len(observations),
            "how": HOW,
            "cars": CARS,
            "steps_per_car": STEPS_PER_CAR,
            "stages": list(STAGE_NAMES),
            "mode": MODE,
            "randomized": True,
            "first_seed": FIRST_SEED,
        },
        "largest_action_difference": largest,
        "mean_action_difference": mean,
        "batch_size": BATCH_SIZE,
        "timed_batches": len(seconds),
        "median_batch_ms": statistics.median(seconds) * 1000,
        "machine": {
            **machine,
            "onnx": version("onnx"),
            "onnxruntime": version("onnxruntime"),
            "provider": PROVIDER,
        },
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="the report to write")
    args = parser.parse_args(argv)

    report = measure(DEFAULT_POLICY_PATH.read_text())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(
        f"{report['observations']['count']} observations: largest difference "
        f"{report['largest_action_difference']:.3g}, mean "
        f"{report['mean_action_difference']:.3g}, median "
        f"{report['median_batch_ms']:.3g} ms per batch of {BATCH_SIZE} -> {args.out}"
    )


if __name__ == "__main__":
    main()

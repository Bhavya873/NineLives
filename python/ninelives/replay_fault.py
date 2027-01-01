"""Flies a saved simulator fault again (fault_cases.py): the same episode, fed the same
actions, on the settings saved beside it.

    python -m ninelives.replay_fault runs/<id>/faults/<steps>-<car>.json

Exits 0 if MuJoCo breaks the car the same way on the same step, 1 if not. Other code,
MuJoCo version or car model than the case's is reported first, since any of them can
change the flight.
"""

import argparse
import logging
import sys
from pathlib import Path

import numpy as np
import yaml

from ninelives.env import batched_sim
from ninelives.fault_cases import FaultCase, read_case, training_sim_config
from ninelives.mujoco_batch import EpisodeFault, mujoco_provenance
from ninelives.provenance import git_sha
from ninelives.saved_settings import read_saved
from ninelives.train_config import TrainConfig

log = logging.getLogger(__name__)


def case_config(path: Path, case: FaultCase) -> TrainConfig:
    """The settings saved beside the case in `path`."""
    settings = path.parent / f"{case.settings_hash}.yaml"
    config, _ = read_saved(settings, yaml.safe_load(settings.read_text()))
    return config


def changed_since(case: FaultCase, config: TrainConfig) -> list[str]:
    """What the flight depends on that is not as it was when the case was saved."""
    now = {**mujoco_provenance(config.inputs.urdf), "git_sha": git_sha()}
    return [
        f"{name} was {getattr(case, name)}, is {now[name]}"
        for name in ("git_sha", "mujoco_version", "car_model_hash")
        if getattr(case, name) != now[name]
    ]


def fly_again(case: FaultCase, config: TrainConfig) -> tuple[EpisodeFault | None, int]:
    """The fault of the case's episode flown again (None if it did not break), and the
    control step it ended on."""
    sim_config = training_sim_config(config, case.stage)
    sim = batched_sim("mujoco", 1, sim_config, 0, 1, config.inputs.urdf)
    sim.set_stage_and_level(case.stage, case.level)
    sim.reset(np.array([case.seed], dtype=np.uint64))
    for step, action in enumerate(case.actions, start=1):
        *_, info = sim.step(np.array([action], dtype=np.float32))
        if info["done"][0]:
            return (info["faults"][0] if info["faults"] else None), step
    return None, len(case.actions)


def is_same_fault(case: FaultCase, fault: EpisodeFault | None, step: int) -> bool:
    return (
        fault is not None
        and step == len(case.actions)
        and (fault.warning, fault.time_s) == (case.warning, case.time_s)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fly a saved simulator fault again.")
    parser.add_argument("case", type=Path, help="runs/<id>/faults/<steps>-<car>.json")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        case = read_case(args.case)
        config = case_config(args.case, case)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(str(error)) from error
    for change in changed_since(case, config):
        log.warning(f"changed since the case: {change}")
    fault, step = fly_again(case, config)
    if is_same_fault(case, fault, step):
        print(f"the same fault again on control step {step}: {case.message}")
        return 0
    happened = "no fault" if fault is None else fault.message
    print(
        f"not the same: the case broke on control step {len(case.actions)} ({case.message}); "
        f"now, on step {step}: {happened}"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())

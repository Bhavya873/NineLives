"""Takes a tiny policy through every tool, from training to replay, in one new folder, and
stops at the first step that fails.

    python -m ninelives.whole_chain [--config <yaml>] [--car current|reported] [--out <folder>]

The steps are train, export (with ONNX parity), score, record, run tables, replay, the Runs
page and the comparison of the test policy with PD; each reads what the earlier ones wrote
into the folder. `summary.json` then holds every step's time, both scores, the comparison's
verdict and counts and the hashes. The policy only tests the tools: it flies
badly and never reaches models/ or the model registry. Needs `ninelives_mujoco` and the dev
extra.
"""

import argparse
import json
import logging
import secrets
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import onnxruntime
import yaml

from ninelives import build_run_triage, compare_policies, export, replay_recording, train
from ninelives.eval import evaluate, run_name, write_report
from ninelives.failure_causes import read_rows
from ninelives.measure_speed import machine_details
from ninelives.mlflow_store import DEFAULT_STORE_DIR
from ninelives.onnx_parity import (
    PARITY_TOLERANCE,
    PROVIDER,
    action_differences,
    collect_observations,
    timed_onnx_actions,
)
from ninelives.recording import RecordRequest
from ninelives.run_files import RUNS_DIR
from ninelives.run_storage import load_storage
from ninelives.run_tables import build_tables
from ninelives.saved_settings import SETTINGS_FILE
from ninelives.setup_loader import load_setup
from ninelives.sim_config import CARS, CONFIGS_DIR, REPO_ROOT, SimInputs, load_sim_config
from ninelives_sim import policy_actions

log = logging.getLogger(__name__)

NOTICE = "This policy is only a test of the tools and flies badly. Never ship or promote it."
DEFAULT_CONFIG = CONFIGS_DIR / "train" / "whole-chain.yaml"
# The run id is stored in the policy file, so the file says what it is.
RUN_ID = "whole-chain-test-of-tools"
STAGE = "A"
CONTROLLERS = ("pd", "ai")
# The block 28,630,000 to 28,630,099 belongs to this command (docs/TECHNICAL.md §8).
FIRST_SEED = 28_630_000
SCORED_SEEDS = 100
RECORDED_SEEDS = 3
PAGE_SEEDS = 10
PAGE_SHARED_FAILURES = 2
# Failures whose message says enough; any other also prints its traceback.
EXPECTED_ERRORS = (OSError, ValueError, SystemExit)


@dataclass(frozen=True)
class Chain:
    """One run of the chain: what was chosen, and where each step's files go."""

    out: Path
    config_path: Path
    # `--set` values for training, so it flies the car the later steps do.
    train_settings: tuple[str, ...]
    inputs: SimInputs
    mode: str

    @property
    def run_dir(self) -> Path:
        return self.out / "runs" / RUN_ID

    @property
    def policy(self) -> Path:
        return self.out / "policy.json"

    @property
    def onnx(self) -> Path:
        return self.out / "policy.onnx"

    @property
    def parity(self) -> Path:
        return self.out / "parity.json"

    @property
    def replayed(self) -> Path:
        return self.out / "replay.json"

    @property
    def page(self) -> Path:
        return self.out / "runs_page"

    @property
    def comparison(self) -> Path:
        return self.out / "comparison.json"

    @property
    def summary(self) -> Path:
        return self.out / "summary.json"

    def name(self, controller: str) -> str:
        return run_name(
            controller, STAGE, self.mode, False, self.inputs.car, False, air=self.inputs.air
        )

    def report(self, controller: str) -> Path:
        return self.out / "results" / f"eval_{self.name(controller)}.json"

    def recordings(self, controller: str) -> Path:
        return self.out / "recordings" / self.name(controller)


@dataclass(frozen=True)
class Step:
    number: int
    name: str
    run: Callable[[Chain], None]


def train_policy(chain: Chain) -> None:
    argv = ["--config", str(chain.config_path), "--run-id", RUN_ID]
    argv += ["--runs-dir", str(chain.run_dir.parent)]
    for setting in chain.train_settings:
        argv += ["--set", setting]
    train.train(argv)


def export_and_compare(chain: Chain) -> None:
    """Exports the policy, then compares the written ONNX file with the written JSON."""
    argv = ["--run", str(chain.run_dir), "--checkpoint", "latest"]
    export.main([*argv, "--out", str(chain.policy), "--onnx", str(chain.onnx)])
    policy_json = chain.policy.read_text()
    config = load_sim_config(chain.mode, STAGE, inputs=chain.inputs)
    observations = collect_observations(
        config, policy_json, "mujoco", FIRST_SEED, chain.inputs.urdf
    )
    session = onnxruntime.InferenceSession(str(chain.onnx), providers=[PROVIDER])
    actions, _ = timed_onnx_actions(session, observations)
    largest, _ = action_differences(actions, policy_actions(policy_json, observations))
    if not largest < PARITY_TOLERANCE:
        raise ValueError(
            f"{chain.onnx.name} and {chain.policy.name} give actions up to {largest:.3g} "
            f"apart; the limit is {PARITY_TOLERANCE:g}"
        )
    chain.parity.write_text(json.dumps({"largest_action_difference": largest}))


def fly(
    chain: Chain, controller: str, episodes: int, record: RecordRequest | None = None
) -> dict[str, Any]:
    return evaluate(
        controller,
        STAGE,
        chain.mode,
        episodes,
        FIRST_SEED,
        chain.policy,
        simulator="mujoco",
        record=record,
        car=chain.inputs.car,
        air=chain.inputs.air,
    )


def score(chain: Chain) -> None:
    for controller in CONTROLLERS:
        report = fly(chain, controller, SCORED_SEEDS)
        write_report(report, chain.report(controller).parent)


def record(chain: Chain) -> None:
    for controller in CONTROLLERS:
        request = RecordRequest("all", chain.recordings(controller))
        fly(chain, controller, RECORDED_SEEDS, request)


def tabulate(chain: Chain) -> None:
    storage = load_storage(root=chain.out)
    for controller in CONTROLLERS:
        build_tables(chain.report(controller), chain.recordings(controller), storage)


def replay_one(chain: Chain) -> None:
    """Flies the test policy's first recording again."""
    path = chain.recordings("ai") / f"seed_{FIRST_SEED}.mcap"
    difference = replay_recording.replay(path, chain.policy)
    if difference is not None:
        raise ValueError(f"{path} flew differently: {difference}")
    result = {"recording": str(path), "seed": FIRST_SEED, "difference": difference}
    chain.replayed.write_text(json.dumps(result))


def write_runs_page(chain: Chain) -> None:
    specs = [
        build_run_triage.EvalSpec("PD", "pd"),
        build_run_triage.EvalSpec("Test policy (tools only)", "ai", chain.policy),
    ]
    build_run_triage.build(
        chain.page,
        specs,
        STAGE,
        chain.mode,
        FIRST_SEED,
        PAGE_SEEDS,
        PAGE_SHARED_FAILURES,
        cars=build_run_triage.Cars(car=chain.inputs.car, air=chain.inputs.air),
    )


def compare_with_pd(chain: Chain) -> None:
    """Runs the compare command on the two run tables."""
    folder = load_storage(root=chain.out).tables / "runs"
    tables = {read_rows(path)[0]["controller"]: str(path) for path in folder.glob("*.parquet")}
    argv = ["--baseline", tables["pd"], "--candidate", "ai", tables["ai"]]
    compare_policies.main([*argv, "--out", str(chain.comparison)])


STEPS = (
    Step(1, "train", train_policy),
    Step(2, "export and ONNX parity", export_and_compare),
    Step(3, "score", score),
    Step(4, "record", record),
    Step(5, "run tables", tabulate),
    Step(6, "replay", replay_one),
    Step(7, "Runs page", write_runs_page),
    Step(8, "compare", compare_with_pd),
)


def run_steps(chain: Chain, steps: Sequence[Step]) -> dict[str, float]:
    """Runs `steps` in order and returns each one's seconds. The first failure exits,
    naming its step."""
    seconds = {}
    for step in steps:
        log.info(f"step {step.number} ({step.name})")
        started = time.perf_counter()
        try:
            step.run(chain)
        except (Exception, SystemExit) as error:
            if not isinstance(error, EXPECTED_ERRORS):
                log.exception("unexpected error")
            cause = f"{type(error).__name__}: {error}"
            raise SystemExit(f"step {step.number} ({step.name}) failed: {cause}") from error
        seconds[step.name] = time.perf_counter() - started
    return seconds


def summarize(chain: Chain, seconds: dict[str, float]) -> dict[str, Any]:
    """The summary, every score and hash read from the files the steps wrote."""
    reports = {name: json.loads(chain.report(name).read_text()) for name in CONTROLLERS}
    settings = yaml.safe_load((chain.run_dir / SETTINGS_FILE).read_text())
    replayed = json.loads(chain.replayed.read_text())
    recording = replay_recording.read_run(Path(replayed["recording"]))
    compared = json.loads(chain.comparison.read_text())["candidates"]["ai"]
    tested = reports["ai"]
    hashes = {
        key: tested[key]
        for key in (
            "git_sha",
            "physics_hash",
            "controller_config_hash",
            "car_model_hash",
            "policy_hash",
            "mujoco_version",
        )
    }
    return {
        "notice": NOTICE,
        "config": str(chain.config_path),
        "car": chain.inputs.car,
        "air": chain.inputs.air,
        "stage": STAGE,
        "mode": chain.mode,
        "first_seed": FIRST_SEED,
        "scored_seeds": SCORED_SEEDS,
        "seconds": seconds,
        "total_seconds": sum(seconds.values()),
        "machine": machine_details(),
        "scores": {name: report["summary"] for name, report in reports.items()},
        "comparison": {
            "verdict": compared["verdict"],
            "fixed": compared["fixed"]["count"],
            "broken": compared["broken"]["count"],
        },
        **json.loads(chain.parity.read_text()),
        "replay": replayed,
        "hashes": {
            **hashes,
            "settings_hash": settings["hash"],
            "generator_config_hash": recording.metadata["generator_config_hash"],
        },
    }


def printed_summary(summary: dict[str, Any]) -> str:
    lines = [summary["notice"]]
    lines += [f"{name}: {taken:.1f} s" for name, taken in summary["seconds"].items()]
    lines.append(f"total: {summary['total_seconds']:.1f} s")
    for name, scores in summary["scores"].items():
        label = "PD" if name == "pd" else "test policy"
        lines.append(
            f"{label}: {scores['success_rate']:.0%} landed, {scores['crash_rate']:.0%} "
            f"crashed, of {summary['scored_seeds']} seeds"
        )
    compared = summary["comparison"]
    lines.append(
        f"test policy against PD: {compared['verdict']}, {compared['fixed']} runs fixed, "
        f"{compared['broken']} broken"
    )
    return "\n".join(lines)


def require_new_folder(out: Path) -> None:
    """Refuses an output folder that exists, or that could put the test policy where git,
    the game or the model registry would pick it up."""
    if out.exists():
        raise ValueError(f"{out} already exists; name a new folder")
    resolved = out.resolve()
    for protected in (REPO_ROOT / "models", DEFAULT_STORE_DIR):
        if resolved.is_relative_to(protected.resolve()):
            raise ValueError(f"{out} is inside {protected}, which the test policy must not reach")
    if not resolved.is_relative_to(REPO_ROOT):
        return
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", str(resolved)], cwd=REPO_ROOT, capture_output=True
    )
    if ignored.returncode != 0:
        raise ValueError(f"{out} is in the repo and git does not ignore it; use runs/")


def require_car_files(config_path: Path, inputs: SimInputs) -> None:
    """Scoring, replay and the Runs page read the car's files, so training must too."""
    files = SimInputs.read(inputs.car, inputs.air)
    differing = [
        name
        for name in ("vehicle_toml", "modes_toml", "controllers_toml", "scenarios_toml", "urdf")
        if getattr(inputs, name) != getattr(files, name)
    ]
    if differing:
        raise ValueError(
            f"{config_path} changes {', '.join(differing)} of car {inputs.car!r}; the policy "
            "would be scored on another car or world than it trained on"
        )


def prepare(config_path: Path, car: str | None, out: Path) -> Chain:
    """Checks the choices and makes the output folder, before anything runs."""
    require_new_folder(out)
    train_settings = () if car is None else (f"car.name={car}",)
    config = load_setup(config_path, train_settings).config
    if config.simulator != "mujoco":
        raise ValueError(f"{config_path} trains on {config.simulator}; this needs mujoco")
    require_car_files(config_path, config.inputs)
    out.mkdir(parents=True)
    return Chain(out.resolve(), config_path.resolve(), train_settings, config.inputs, config.mode)


def default_out() -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return RUNS_DIR / "whole_chain" / f"{stamp}-{secrets.token_hex(3)}"


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Fly the whole chain once, as a test of it.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG, help="training YAML")
    parser.add_argument("--car", choices=tuple(CARS), help="which car (default: the YAML's)")
    parser.add_argument("--out", type=Path, help="a new folder (default: under runs/whole_chain)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        chain = prepare(args.config, args.car, args.out or default_out())
    except (OSError, ValueError, yaml.YAMLError) as error:
        parser.error(str(error))
    print(f"{NOTICE}\nwriting to {chain.out}", flush=True)
    summary = summarize(chain, run_steps(chain, STEPS))
    chain.summary.write_text(json.dumps(summary, indent=2) + "\n")
    print(f"{printed_summary(summary)}\nwrote {chain.summary}")


if __name__ == "__main__":
    main()

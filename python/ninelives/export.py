"""Exports a trained policy to the JSON the Rust runtime and the browser load, and to
ONNX for other runtimes (SPEC §9.12).

    python -m ninelives.export --run runs/<name> --out models/policy.json
    python -m ninelives.export --run runs/<name> --viewer   # also the training viewer files
    python -m ninelives.export --viewer-curve [--run-id flight-r4] [--episodes 200]
    python -m ninelives.export --onnx runs/policy.onnx [--policy models/policy.json]
    python -m ninelives.export --run runs/<name> --out <json> --onnx <onnx>   # both files
    python -m ninelives.export --run runs/<name> --out <json> --mlflow [DIR]  # also register

The file holds the VecNormalize statistics and the MLP layers (SB3's
`mlp_extractor.policy_net` plus `action_net`), row-major `out × in`. Viewer checkpoints
are up to 8 evenly spaced numbered checkpoints, rounded to 4 significant digits, written
to `web/public/checkpoints/<run-id>/<n>.json` (under 3 MB together).

`--viewer-curve` flies those committed checkpoints under the Hybrid in the CURRENT physics
(every stage A-F, a few hundred seeded episodes each) and writes `curve.json` beside them,
the data the viewer's chart loads. It is a re-evaluation of old policies in today's
physics, not the training history, and the file says so (`CURVE_TITLE`).

`--onnx` converts a policy JSON to ONNX (`onnx_policy.py`): the one `--run` just wrote,
or without `--run` the file given by `--policy`, which is only read.

`--mlflow` registers the policy `--run` exported as a model version in the local MLflow
store (`model_registry.py`, SPEC §9.13).
"""

import argparse
import json
import logging
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import VecNormalize
from torch import nn

from ninelives.mlflow_store import DEFAULT_STORE_DIR, load_mlflow_module
from ninelives.play_moments import trained_on_moments
from ninelives.provenance import git_sha
from ninelives.run_files import DEFAULT_POLICY_PATH, load_model_and_normalizer
from ninelives.sim_config import REPO_ROOT
from ninelives_sim import obs_schema_hash, policy_format

log = logging.getLogger(__name__)

VIEWER_DIR = REPO_ROOT / "web" / "public" / "checkpoints"
VIEWER_MAX_CHECKPOINTS = 8
VIEWER_MAX_BYTES = 3_000_000
VIEWER_SIGNIFICANT_DIGITS = 4
CURVE_TITLE = "Checkpoint evaluation under current physics"
CURVE_FILE = "curve.json"
CURVE_STAGES = ("A", "B", "C", "D", "E", "F")
CURVE_MODE = "realistic"
CURVE_EPISODES = 200
CURVE_FIRST_SEED = 0


def export_policy(
    model: PPO, normalizer: VecNormalize, run_id: str, digits: int | None = None
) -> dict[str, Any]:
    """The policy file's contents; `digits` rounds every number to that many
    significant digits (None keeps full float32 precision)."""
    stats = normalizer.obs_rms
    file_format, version = policy_format()
    return {
        "format": file_format,
        "version": version,
        "obs_schema_hash": obs_schema_hash(),
        "obs_dim": int(stats.mean.shape[0]),
        "act_dim": int(model.action_space.shape[0]),
        "obs_norm": {
            "mean": rounded(stats.mean.tolist(), digits),
            "var": rounded(stats.var.tolist(), digits),
            "eps": float(normalizer.epsilon),
            "clip": float(normalizer.clip_obs),
        },
        "layers": policy_layers(model, digits),
        "action": {"clip": [-1, 1], "map": "(a+1)/2"},
        "trained": {"run_id": run_id, "steps": int(model.num_timesteps), "git_sha": git_sha()},
    }


def policy_layers(model: PPO, digits: int | None) -> list[dict[str, Any]]:
    """The actor's dense layers in order, each with the activation that follows it."""
    modules = [*model.policy.mlp_extractor.policy_net, model.policy.action_net]
    layers = []
    for index, module in enumerate(modules):
        if not isinstance(module, nn.Linear):
            continue
        following = modules[index + 1] if index + 1 < len(modules) else None
        if following is not None and not isinstance(following, (nn.Tanh, nn.Linear)):
            raise ValueError(f"export supports tanh MLPs only, found {following}")
        layers.append(
            {
                "w": rounded(module.weight.detach().flatten().tolist(), digits),
                "b": rounded(module.bias.detach().tolist(), digits),
                "in": module.in_features,
                "out": module.out_features,
                "act": "tanh" if isinstance(following, nn.Tanh) else "none",
            }
        )
    return layers


def rounded(values: list[float], digits: int | None) -> list[float]:
    """`values` rounded to `digits` significant digits (unchanged when None)."""
    if digits is None:
        return values
    return [float(f"{value:.{digits}g}") for value in values]


def evenly_spaced(items: list[Path], count: int) -> list[Path]:
    """Up to `count` items spread evenly from first to last (both kept)."""
    if len(items) <= count:
        return items
    picks = {round(index * (len(items) - 1) / (count - 1)) for index in range(count)}
    return [items[index] for index in sorted(picks)]


def export_viewer_checkpoints(run_dir: Path, shipped: Path) -> list[Path]:
    """SPEC §9.12: the training viewer's checkpoint files for this run. They run up to
    the shipped policy (`shipped`, the folder exported to models/policy.json), which is
    always the last one, so the viewer ends on the policy the game plays."""
    shipped_steps = load_model_and_normalizer(shipped)[0].num_timesteps
    folders = [folder for folder in (run_dir / "checkpoints").iterdir() if folder.name.isdigit()]
    earlier = [folder for folder in folders if int(folder.name) < shipped_steps]
    earlier.sort(key=lambda folder: int(folder.name))
    numbered = [*evenly_spaced(earlier, VIEWER_MAX_CHECKPOINTS - 1), shipped]
    policies = []
    for folder in numbered:
        model, normalizer = load_model_and_normalizer(folder)
        policy = export_policy(model, normalizer, run_dir.name, VIEWER_SIGNIFICANT_DIGITS)
        policies.append(json.dumps(policy, separators=(",", ":")))
    # Check the size before touching any file, so a failed export changes nothing.
    total_bytes = sum(len(text.encode()) for text in policies)
    if total_bytes > VIEWER_MAX_BYTES:
        raise ValueError(
            f"viewer checkpoints would be {total_bytes} bytes, over {VIEWER_MAX_BYTES}"
        )
    out_dir = VIEWER_DIR / run_dir.name
    out_dir.mkdir(parents=True, exist_ok=True)
    for old_file in out_dir.glob("*.json"):
        if old_file.name != CURVE_FILE:
            old_file.unlink()  # a re-export may write fewer files than the last one
    written = []
    for number, text in enumerate(policies, start=1):
        path = out_dir / f"{number}.json"
        path.write_text(text)
        written.append(path)
    write_viewer_index(out_dir.parent)
    return written


def write_viewer_index(viewer_dir: Path = VIEWER_DIR) -> Path:
    """Writes `index.json` listing every exported run (sorted by run id, so the last one
    is the newest when ids are numbered like stage-a-004) and its checkpoint files in
    training order, with each one's step count, for the training viewer (SPEC §11.6)."""
    runs = []
    run_dirs = sorted(folder for folder in viewer_dir.iterdir() if folder.is_dir())
    for run_dir in run_dirs:
        numbered = [path for path in run_dir.glob("*.json") if path.stem.isdigit()]
        files = sorted(numbered, key=lambda path: int(path.stem))
        checkpoints = []
        for path in files:
            steps = json.loads(path.read_text())["trained"]["steps"]
            checkpoints.append({"file": path.name, "steps": steps})
        runs.append({"run_id": run_dir.name, "checkpoints": checkpoints})
    index = viewer_dir / "index.json"
    index.write_text(json.dumps({"runs": runs}, indent=2) + "\n")
    return index


def curve_data(
    run_dir: Path, episodes: int = CURVE_EPISODES, first_seed: int = CURVE_FIRST_SEED
) -> dict[str, Any]:
    """The viewer's curve: each committed checkpoint of `run_dir` (a folder of `<n>.json`
    files listed in the parent's `index.json`) flown by the Hybrid in the current physics on
    every stage, with the success, save and crash rates. Carries the physics, controller and
    policy hashes so a stale curve is detectable."""
    from ninelives.eval import evaluate  # Imported late: it pulls in the sim extension.

    index = json.loads((run_dir.parent / "index.json").read_text())
    run = next(entry for entry in index["runs"] if entry["run_id"] == run_dir.name)
    rows = []
    shared: dict[str, Any] = {}
    for entry in run["checkpoints"]:
        policy_json = (run_dir / entry["file"]).read_text()
        stages = {}
        for stage in CURVE_STAGES:
            report = evaluate(
                "hybrid", stage, CURVE_MODE, episodes, first_seed, policy_json=policy_json
            )
            summary = report["summary"]
            stages[stage] = {
                "success_rate": summary["success_rate"],
                "save_rate": summary["save_rate"],
                "crash_rate": summary["crash_rate"],
            }
            shared = {
                key: report[key] for key in ("physics_hash", "controller_config_hash", "git_sha")
            }
            policy_hash = report["policy_hash"]
        rows.append(
            {
                "file": entry["file"],
                "steps": entry["steps"],
                "policy_hash": policy_hash,
                "stages": stages,
            }
        )
    return {
        "title": CURVE_TITLE,
        "what": (
            "The committed checkpoints re-evaluated by the Hybrid in the current physics. "
            "Not the training history: each point is how that old policy flies today."
        ),
        "run_id": run_dir.name,
        "controller": "hybrid",
        "mode": CURVE_MODE,
        "episodes": episodes,
        "first_seed": first_seed,
        "stages": list(CURVE_STAGES),
        **shared,
        "checkpoints": rows,
    }


def write_curve(run_dir: Path, episodes: int = CURVE_EPISODES) -> Path:
    """Writes `curve.json` into `run_dir`; returns its path."""
    path = run_dir / CURVE_FILE
    path.write_text(json.dumps(curve_data(run_dir, episodes), indent=2) + "\n")
    return path


def export_parser() -> argparse.ArgumentParser:
    """The command line's options (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Export a trained policy to JSON or ONNX.")
    parser.add_argument("--run", type=Path, help="runs/<name>")
    parser.add_argument("--checkpoint", help="best (default), latest or a step count")
    parser.add_argument("--out", type=Path, help="policy JSON to write (default: the shipped one)")
    parser.add_argument("--viewer", action="store_true", help="also write viewer checkpoints")
    parser.add_argument(
        "--viewer-curve", action="store_true", help="evaluate the committed viewer checkpoints"
    )
    parser.add_argument("--run-id", default=None, help="with --viewer-curve (default: newest)")
    parser.add_argument("--episodes", type=int, default=CURVE_EPISODES, help="per stage")
    parser.add_argument("--onnx", type=Path, help="also, or only, write this .onnx file")
    parser.add_argument(
        "--policy",
        type=Path,
        help="policy JSON for --onnx without --run (default: the shipped one)",
    )
    parser.add_argument(
        "--mlflow",
        type=Path,
        nargs="?",
        const=DEFAULT_STORE_DIR,
        metavar="DIR",
        help="with --run, register the policy in the MLflow store in DIR (default: mlruns/)",
    )
    return parser


def check_options(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Stops with a usage message on options that do not go together."""
    if args.onnx and args.onnx.suffix != ".onnx":
        parser.error(f"--onnx must name a .onnx file, not {args.onnx}")
    if args.onnx and args.viewer_curve:
        parser.error("--onnx does not go with --viewer-curve")
    if args.policy and (args.onnx is None or args.run):
        parser.error("--policy is the file to convert: use it with --onnx and without --run")
    if args.mlflow and (args.run is None or args.viewer_curve):
        parser.error("--mlflow registers an exported run: use it with --run")
    if args.run or args.viewer_curve:
        return
    if args.onnx is None:
        parser.error("--run is required (or use --onnx or --viewer-curve)")
    if args.out or args.checkpoint or args.viewer:
        parser.error("--out, --checkpoint and --viewer need --run")


def export_run(args: argparse.Namespace) -> None:
    """Exports a run's checkpoint to policy JSON, then whatever else was asked for."""
    checkpoint = args.checkpoint or "best"
    out = args.out or DEFAULT_POLICY_PATH
    folder = args.run / checkpoint
    if checkpoint.isdigit():
        folder = args.run / "checkpoints" / checkpoint
    if not folder.is_dir():
        raise SystemExit(
            f"{folder} does not exist (best/ appears after the first 1M-step eval); "
            "try --checkpoint latest"
        )
    # Before any file is written, so a store that cannot be used changes nothing.
    register = None if args.mlflow is None else registration(args.mlflow.resolve(), args.run)
    model, normalizer = load_model_and_normalizer(folder)
    policy_json = json.dumps(export_policy(model, normalizer, args.run.name))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(policy_json)
    log.info(f"wrote {out} ({model.num_timesteps} steps)")
    if args.onnx:
        convert_to_onnx(out, args.onnx)
    if args.viewer:
        for path in export_viewer_checkpoints(args.run, folder):
            log.info(f"wrote {path}")
    if register is not None:
        register(policy_json)


def registration(store: Path, run_dir: Path) -> Callable[[str], None]:
    """Opens the MLflow store in `store` and returns what registers a policy file's text
    there, linked to the MLflow run of `run_dir` if it has one."""
    tracking = load_mlflow_module("run_tracking")
    client, _ = tracking.open_store(store)
    run_id = tracking.linked_run_id(client, run_dir)
    return partial(
        tracking.register_export,
        client,
        store,
        run_id=run_id,
        trained_on_play_moments=trained_on_moments(run_dir),
    )


def convert_to_onnx(policy_path: Path, onnx_path: Path) -> None:
    """Writes the ONNX form of the policy file at `policy_path` to `onnx_path`."""
    try:
        # Imported late: onnx is a dev dependency and training imports this module.
        from ninelives.onnx_policy import write_onnx
    except ModuleNotFoundError as error:
        raise SystemExit(f'--onnx needs {error.name}: pip install -e "python[dev]"') from error
    try:
        write_onnx(policy_path.read_text(), onnx_path)
    except (OSError, ValueError) as error:
        raise SystemExit(f"cannot convert {policy_path} to ONNX: {error}") from error
    log.info(f"wrote {onnx_path}")


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = export_parser()
    args = parser.parse_args(argv)
    check_options(parser, args)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.viewer_curve:
        index = json.loads((VIEWER_DIR / "index.json").read_text())
        run_id = args.run_id or index["runs"][-1]["run_id"]
        log.info(f"wrote {write_curve(VIEWER_DIR / run_id, args.episodes)}")
    elif args.run:
        export_run(args)
    else:
        convert_to_onnx(args.policy or DEFAULT_POLICY_PATH, args.onnx)


if __name__ == "__main__":
    main()

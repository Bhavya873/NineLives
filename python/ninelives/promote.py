"""Makes a registered policy the champion, only if its eval reports pass the keep rule
(`keep_rule.py`, SPEC §9.13).

    python -m ninelives.promote --report <candidate.json> ... --best <best.json> ... \
        --margin <points> [--mlflow DIR] [--no-play]

Each file is one `ninelives.eval` report, so one cell (stage and mode). The `play`
cell is the report of `ninelives.eval_play`. The `--report` files are of a registered
policy. The `--best` files are of the champion, or before the first
promotion of the shipped `models/policy.json`. A cell must have been scored the same way on
both sides, and two MuJoCo reports must carry the same physics fingerprint, from one platform
(`ninelives.physics_fingerprint`). A candidate whose registry record says it trained on play
moments needs the `play` cell. One without a record needs the cell too, unless `--no-play`
states that it did not train on moments. A refused promotion exits non-zero and changes
nothing.
"""

import argparse
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ninelives import fingerprint
from ninelives.eval_play import PLAY_CELL
from ninelives.fingerprint import PhysicsFingerprint
from ninelives.keep_rule import Scores, keep_or_revert
from ninelives.mlflow_store import DEFAULT_STORE_DIR, load_mlflow_module
from ninelives.run_files import DEFAULT_POLICY_PATH
from ninelives_sim import text_hash

if TYPE_CHECKING:  # For the annotation only: MLflow is optional.
    from mlflow.entities.model_registry import ModelVersion

log = logging.getLogger(__name__)

# What must be equal in a cell's two reports for their success rates to be comparable.
# git_sha is left out: it changes with every commit.
SAME_SETTINGS = (
    "controller",
    "first_seed",
    "randomized",
    "widened",
    "physics_hash",
    "controller_config_hash",
)
# Only MuJoCo reports have these (obstacles_hash: only stage G's), so two reports without
# one are equal in it.
SIMULATOR_SETTINGS = ("simulator", "mujoco_version", "car_model_hash", "obstacles_hash")
# The same for the `play` cell, which has no seeds: its episodes are the moments file's.
SAME_PLAY_SETTINGS = ("controller", "physics_hash", "controller_config_hash", "moments_hash")


@dataclass(frozen=True)
class Report:
    """The parts of one eval report that promotion uses."""

    path: Path
    cell: str
    policy_hash: str
    # SAME_SETTINGS (SAME_PLAY_SETTINGS for `play`), SIMULATOR_SETTINGS and the episode count.
    settings: dict[str, Any]
    summary: dict[str, Any]
    # None for a report made without one.
    physics_fingerprint: PhysicsFingerprint | None


def read_report(path: Path) -> Report:
    """Reads one eval report; exits naming the file if it is not a usable one."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise SystemExit(f"cannot read the eval report {path}: {error}") from error
    try:
        summary = data["summary"]
        is_play = data.get("cell") == PLAY_CELL
        names = SAME_PLAY_SETTINGS if is_play else SAME_SETTINGS
        settings = {name: data[name] for name in names}
        settings.update({name: data.get(name) for name in SIMULATOR_SETTINGS})
        settings["simulator"] = data.get("simulator", "rapier")
        settings["episodes"] = summary["episodes"]
        cell = PLAY_CELL if is_play else f"{data['stage']}_{data['mode']}"
        policy_hash = data["policy_hash"]
        summary["success_rate"]  # Must be there; the rule judges its value.
        flown = fingerprint.from_report(data)
    except (KeyError, TypeError, ValueError) as error:
        raise SystemExit(f"{path} is not an eval report: missing or bad {error}") from error
    if not isinstance(policy_hash, str) or not re.fullmatch("[0-9a-f]+", policy_hash):
        raise SystemExit(f"{path} has no policy_hash: evaluate with --controller ai or hybrid")
    return Report(path, cell, policy_hash, settings, summary, flown)


def read_side(paths: list[Path]) -> dict[str, Report]:
    """One side's reports by cell; exits if they are of two policies or repeat a cell."""
    reports: dict[str, Report] = {}
    first = read_report(paths[0])
    for report in [first, *map(read_report, paths[1:])]:
        if report.policy_hash != first.policy_hash:
            raise SystemExit(f"{report.path} and {first.path} are reports of different policies")
        if report.cell in reports:
            raise SystemExit(
                f"{report.path} repeats the cell {report.cell} of {reports[report.cell].path}"
            )
        reports[report.cell] = report
    return reports


def check_comparable(best: dict[str, Report], candidate: dict[str, Report]) -> None:
    """Exits if a cell was not scored the same way on both sides. A cell that only one
    side has is left to the rule."""
    for cell in sorted(best.keys() & candidate.keys()):
        old, new = best[cell], candidate[cell]
        for name, value in new.settings.items():
            if old.settings[name] != value:
                raise SystemExit(
                    f"{new.path} cannot be compared with {old.path}: {name} is {value!r} "
                    f"and {old.settings[name]!r}"
                )
        if new.settings["simulator"] == "mujoco":
            check_same_physics(old, new)


def check_same_physics(old: Report, new: Report) -> None:
    """Exits unless both MuJoCo reports were flown on the same physics."""
    before, after = old.physics_fingerprint, new.physics_fingerprint
    if before is None or after is None:
        missing = " and ".join(str(r.path) for r in (old, new) if r.physics_fingerprint is None)
        raise SystemExit(
            f"{missing}: {fingerprint.NO_FINGERPRINT}, so the physics it was scored on is "
            "unknown; score it again into a new folder"
        )
    refusal = f"{new.path} cannot be compared with {old.path}"
    reason = fingerprint.incomparable(before, after)
    if reason is not None:
        raise SystemExit(f"{refusal}: {reason}")
    changed = fingerprint.changed_flights(before, after)
    if changed:
        raise SystemExit(f"{refusal}: the physics changed in {', '.join(changed)}")


def scores(reports: dict[str, Report]) -> Scores:
    """The reports in the shape the keep rule takes."""
    return {cell: report.summary for cell, report in reports.items()}


def check_play_cell(
    recorded: str | None, candidate: dict[str, Report], policy_hash: str, no_play: bool
) -> None:
    """Exits unless the `play` cell is there when it must be. `recorded` is the version's
    `PLAY_TAG`: "true", "false" or None (not recorded)."""
    if recorded == "true" and no_play:
        raise SystemExit(
            f"--no-play cannot be used: policy {policy_hash} was trained on play moments"
        )
    if PLAY_CELL in candidate or recorded == "false" or no_play:
        return
    if recorded == "true":
        raise SystemExit(
            f"not promoted: policy {policy_hash} was trained on play moments, so it needs the "
            "play cell; score both sides with python -m ninelives.eval_play"
        )
    raise SystemExit(
        f"not promoted: whether policy {policy_hash} was trained on play moments is not "
        "recorded; add the play reports of both sides, or pass --no-play if it was not"
    )


def promote(
    store: Path,
    report_paths: list[Path],
    best_paths: list[Path],
    margin: float,
    no_play: bool = False,
) -> str:
    """Sets the champion alias if the candidate passes the rule; returns what was done.
    Exits with the reason otherwise."""
    candidate = read_side(report_paths)
    best = read_side(best_paths)
    check_comparable(best, candidate)
    try:
        verdict = keep_or_revert(scores(best), scores(candidate), margin)
    except ValueError as error:
        raise SystemExit(f"--margin: {error}") from error
    # Opening a folder without a store would create an empty one.
    if not (store / "mlflow.db").is_file():
        raise SystemExit(f"{store} has no MLflow store; pass the --mlflow folder used to register")
    tracking = load_mlflow_module("run_tracking")
    registry = load_mlflow_module("model_registry")
    from mlflow.exceptions import MlflowException  # Only after the telemetry switch above.

    client, _ = tracking.open_store(store)
    candidate_hash = next(iter(candidate.values())).policy_hash
    best_hash = next(iter(best.values())).policy_hash
    try:
        version = registry.find_version(client, candidate_hash)
        if version is None:
            raise SystemExit(
                f"policy {candidate_hash} of the --report files is not registered in {store}; "
                "register it with: python -m ninelives.export --run runs/<name> --mlflow"
            )
        check_best_policy(registry.champion_version(client), best_hash)
        recorded = version.tags.get(registry.PLAY_TAG)
        check_play_cell(recorded, candidate, candidate_hash, no_play)
        if verdict.decision != "kept":
            raise SystemExit(f"not promoted: {verdict.reason}")
        registry.set_champion(client, version)
    except MlflowException as error:
        raise SystemExit(f"cannot use the model registry in {store}: {error}") from error
    return f"{registry.MODEL_NAME} version {version.version} is the champion: {verdict.reason}"


def check_best_policy(champion: "ModelVersion | None", best_hash: str) -> None:
    """Exits unless `best_hash` is the policy to beat: the champion's, or with no champion
    the shipped policy's."""
    if champion is None:
        expected = text_hash([DEFAULT_POLICY_PATH.read_text()])
        name = f"the shipped {DEFAULT_POLICY_PATH.name}, as there is no champion yet"
    else:
        expected = champion.tags["policy_hash"]
        name = f"the champion, version {champion.version}"
    if best_hash != expected:
        raise SystemExit(
            f"the --best reports are of policy {best_hash}; they must be of {name} ({expected})"
        )


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Make a registered policy the champion.")
    parser.add_argument(
        "--report", type=Path, nargs="+", required=True, help="eval reports of the candidate"
    )
    parser.add_argument(
        "--best",
        type=Path,
        nargs="+",
        required=True,
        help="eval reports of the champion, or of the shipped policy before there is one",
    )
    parser.add_argument(
        "--margin", type=float, required=True, help="points the mean success rate must gain"
    )
    parser.add_argument(
        "--mlflow",
        type=Path,
        default=DEFAULT_STORE_DIR,
        metavar="DIR",
        help="the MLflow store the policy is registered in (default: mlruns/ in the repo)",
    )
    parser.add_argument(
        "--no-play",
        action="store_true",
        help="the candidate, with no record either way, was not trained on play moments",
    )
    args = parser.parse_args(argv)
    # progress messages go to the console
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    store = args.mlflow.resolve()
    log.info(promote(store, args.report, args.best, args.margin, args.no_play))


if __name__ == "__main__":
    main()

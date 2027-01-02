"""Keeps one record per idea: what was predicted, what happened and why it was kept or
dropped (docs/ideas.md).

    python -m ninelives.ideas start <name> --idea <sentence> --predict <effect> --stage F \\
        --seed <first> --episodes <n> --arm <name> [training seeds...] --arm ... \\
        --check name=<name> measure=gap|broken arm=<arm> against=<arm> limit=<number> \\
                [group=<group>] [seeds=<training seed>,...] [--check ...]
    python -m ninelives.ideas finish <name> --runs <arm> <runs.parquet>... --runs ...
    python -m ninelives.ideas list

Commit the record `start` writes before flying anything. `finish` takes one `runs` table per
training seed of each arm, in the plan's order, and one for an arm without training seeds.
"""

import argparse
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ninelives.compare_policies import Batch, read_batch, require_comparable, require_one_recipe
from ninelives.eval import flyable_seeds
from ninelives.idea_record import (
    IDEAS_DIR,
    MODES,
    Check,
    Plan,
    Record,
    changed_fields,
    check_plan,
    first_committed,
    read_record,
    record_path,
    write_record,
)
from ninelives.idea_verdict import (
    Tables,
    decide,
    linked_recordings,
    pick_runs,
    reason,
    recordings_note,
    run_checks,
)
from ninelives.mlflow_store import DEFAULT_STORE_DIR, load_mlflow_module
from ninelives.provenance import contains_commit
from ninelives.run_space import keep
from ninelives.run_storage import RunStorage, load_storage
from ninelives.sim_config import CARS, DEFAULT_CAR, REPO_ROOT, SimInputs, load_sim_config
from ninelives.train_config import ALL_STAGE_NAMES, SCENARIO_STAGE
from ninelives_sim import text_hash

log = logging.getLogger(__name__)

CHECK_KEYS = ("name", "measure", "arm", "against", "limit", "group", "seeds")
REQUIRED_CHECK_KEYS = CHECK_KEYS[:5]

Arms = Mapping[str, Sequence[Batch]]


def start(name: str, plan: Plan, repo: Path = REPO_ROOT) -> Path:
    """Writes the record of a new idea and returns its file."""
    check_plan(plan)
    path = record_path(repo, name)
    if path.exists():
        raise ValueError(f"{path} exists: an idea is started once, so give a new one another name")
    write_record(path, Record(plan))
    return path


def read_arms(plan: Plan, tables: Tables) -> dict[str, list[Batch]]:
    """Each arm's batches, refusing a wrong number of tables or a batch given twice."""
    if tables.keys() != plan.arms.keys():
        raise ValueError(f"give --runs for each of the arms {', '.join(plan.arms)}, and no other")
    for arm, seeds in plan.arms.items():
        wanted = max(1, len(seeds))
        if len(tables[arm]) != wanted:
            raise ValueError(
                f"arm {arm!r} takes {wanted} runs tables, one per training seed in the order "
                f"{seeds or 'of its single batch'}, not {len(tables[arm])}"
            )
    arms = {arm: [read_batch(path) for path in tables[arm]] for arm in plan.arms}
    owners: dict[str, str] = {}
    for arm, batches in arms.items():
        require_one_recipe(f"arm {arm}", batches)
        for batch in batches:
            owner = owners.setdefault(batch.header["batch_id"], arm)
            if owner != arm:
                raise ValueError(f"{batch.path} is given for both arm {owner} and arm {arm}")
    return arms


def planned_seeds(plan: Plan, shared: Mapping[str, Any]) -> set[int]:
    """The seeds the plan's evals fly: all of its seeds, but for stage G's impossible
    ones. `shared` holds the batches' settings."""
    seeds = range(plan.first_seed, plan.first_seed + plan.episodes)
    if plan.stage != SCENARIO_STAGE:
        return set(seeds)
    inputs = SimInputs.read(plan.car)
    if text_hash([inputs.obstacles_toml]) != shared["obstacles_hash"]:
        raise ValueError(
            "configs/obstacles.toml is not what the batches were flown with, so which seeds "
            "are impossible cannot be told; fly them again"
        )
    config = load_sim_config(
        plan.mode,
        plan.stage,
        plan.randomized,
        randomize_mode=shared.get("randomize_mode", True),
        inputs=inputs,
    )
    return set(flyable_seeds(config, seeds))


def check_flown(plan: Plan, arms: Arms, start_commit: str, repo: Path) -> None:
    """Refuses batches flown with other settings or seeds than the plan's, or before it."""
    batches = [batch for arm in arms.values() for batch in arm]
    shared = require_comparable(batches)
    for name in ("stage", "mode", "car", "randomized"):
        if shared[name] != getattr(plan, name):
            raise ValueError(
                f"the batches were flown with {name} {shared[name]!r}, but the plan says "
                f"{getattr(plan, name)!r}"
            )
    flown = set(batches[0].runs)
    if flown != planned_seeds(plan, shared):
        raise ValueError(
            f"the batches flew {len(flown)} seeds from {min(flown)} to {max(flown)}, but the "
            f"plan says {plan.episodes} from {plan.first_seed}"
        )
    for batch in batches:
        commit = batch.header["git_sha"]
        if contains_commit(commit, start_commit, repo) is not True:
            raise ValueError(
                f"{batch.path} was flown at commit {commit}, which does not contain the start "
                f"commit {start_commit}: commit the record first, then fly"
            )


def linked_runs(store: Path, plan: Plan, arms: Arms) -> Mapping[str, Sequence[str | None]]:
    """Each batch's MLflow run id, None if its policy is not tracked. Refuses a run trained
    with another seed than the plan gives that batch."""
    # Opening a folder without a store would create an empty one.
    if not (store / "mlflow.db").is_file():
        return {arm: [None] * len(batches) for arm, batches in arms.items()}
    tracking = load_mlflow_module("run_tracking")
    registry = load_mlflow_module("model_registry")
    from mlflow.exceptions import MlflowException  # Only after the telemetry switch above.

    client, _ = tracking.open_store(store)
    found: dict[str, list[str | None]] = {}
    for arm, batches in arms.items():
        found[arm] = []
        for batch, seed in zip(batches, plan.arms[arm] or [None], strict=True):
            policy = batch.header["policy_hash"]
            try:
                version = None if policy is None else registry.find_version(client, policy)
                run_id = None if version is None else version.run_id or None
                trained = None if run_id is None else client.get_run(run_id).data.params.get("seed")
            except MlflowException as error:
                raise ValueError(
                    f"cannot read the run of {batch.path} in {store}: {error}"
                ) from error
            if seed is not None and trained is not None and trained != str(seed):
                raise ValueError(
                    f"{batch.path} is given for training seed {seed} of arm {arm!r}, but MLflow "
                    f"run {run_id} trained its policy with seed {trained}"
                )
            found[arm].append(run_id)
    return found


def arm_results(
    plan: Plan, arms: Arms, run_ids: Mapping[str, Sequence[str | None]]
) -> dict[str, Any]:
    return {
        arm: {
            "controller": batches[0].header["controller"],
            "batches": [
                {
                    "training_seed": seed,
                    **{name: batch.header[name] for name in ("batch_id", "git_sha", "policy_hash")},
                    "mlflow_run_id": run_id,
                }
                for seed, batch, run_id in zip(
                    plan.arms[arm] or [None], batches, run_ids[arm], strict=True
                )
            ],
        }
        for arm, batches in arms.items()
    }


def finish(
    name: str,
    tables: Tables,
    storage: RunStorage,
    store: Path = DEFAULT_STORE_DIR,
    repo: Path = REPO_ROOT,
) -> Record:
    """Judges a started idea on its batches, marks its recordings to keep and writes the
    result into its record. Raises ValueError, writing nothing, if it must be refused."""
    path = record_path(repo, name)
    record = read_record(path)
    if record.result is not None:
        raise ValueError(f"{path} already has a result; an idea is finished once")
    start_commit, first = first_committed(repo, path)
    changes = changed_fields(first.plan, record.plan)
    if changes:
        raise ValueError(
            f"{path}: {', '.join(changes)} changed after start (commit {start_commit[:8]}); "
            "put the plan back, or start a new idea"
        )
    plan = record.plan
    arms = read_arms(plan, tables)
    check_flown(plan, arms, start_commit, repo)
    run_ids = linked_runs(store, plan, arms)
    checks, watched = run_checks(plan, tables)
    picked = pick_runs(watched)
    note = recordings_note(watched, picked)
    result = {
        "decision": decide([check["outcome"] for check in checks]),
        "reason": reason(plan.checks, checks),
        "start_commit": start_commit,
        "arms": arm_results(plan, arms, run_ids),
        "checks": checks,
        "recordings": picked,
        **({} if note is None else {"recordings_note": note}),
    }
    # Before the record names them, so a record never links to a run that may be deleted.
    if picked:
        keep(storage, linked_recordings(picked))
    finished = Record(plan, record.note, result)
    write_record(path, finished)
    return finished


def describe(name: str, record: Record) -> str:
    """One idea for a person to read, its note apart from its result."""
    plan, result = record.plan, record.result
    lines = [
        f"{plan.started_utc[:10]}  {name}: {result['decision'] if result else 'not finished'}",
        f"  idea: {plan.idea}",
    ]
    if result:
        lines.append(f"  reason: {result['reason']}")
    if record.note.strip():
        lines.append(f"  note (a person's, not part of the result): {record.note.strip()}")
    return "\n".join(lines)


def listing(repo: Path = REPO_ROOT) -> str:
    """Every idea, the newest start first."""
    records = [(path.stem, read_record(path)) for path in (repo / IDEAS_DIR).glob("*.yaml")]
    records.sort(
        key=lambda item: (datetime.fromisoformat(item[1].plan.started_utc), item[0]), reverse=True
    )
    return "\n\n".join(describe(*item) for item in records) or "no ideas yet"


def named(values: Sequence[Sequence[str]], option: str) -> dict[str, list[str]]:
    """The values of a repeated option, each a name followed by what belongs to it."""
    found: dict[str, list[str]] = {}
    for name, *rest in values:
        if name in found:
            raise ValueError(f"{option} names {name!r} twice")
        found[name] = rest
    return found


def whole_numbers(texts: Sequence[str], what: str) -> list[int]:
    try:
        return [int(text) for text in texts]
    except ValueError as error:
        raise ValueError(f"{what} must be whole numbers, not {', '.join(texts)}") from error


def parse_check(words: Sequence[str]) -> Check:
    """One `--check` from its key=value words; a value may hold "=" itself."""
    values: dict[str, str] = {}
    for word in words:
        key, equals, value = word.partition("=")
        if not equals or key not in CHECK_KEYS or key in values:
            raise ValueError(f"--check takes each of {', '.join(CHECK_KEYS)} once, not {word!r}")
        values[key] = value
    missing = [key for key in REQUIRED_CHECK_KEYS if key not in values]
    if missing:
        raise ValueError(f"--check {' '.join(words)} lacks {', '.join(missing)}")
    try:
        limit = float(values["limit"])
    except ValueError as error:
        raise ValueError(f"limit must be a number, not {values['limit']!r}") from error
    seeds = values.get("seeds")
    return Check(
        values["name"],
        values["measure"],
        values["arm"],
        values["against"],
        limit,
        values.get("group"),
        None if seeds is None else whole_numbers(seeds.split(","), "seeds"),
    )


def parser_with_commands() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Keep a record of every idea.")
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("start", help="write the plan of a new idea")
    new.add_argument("name", help="small letters and digits joined by hyphens")
    new.add_argument("--idea", required=True, help="the idea in one sentence")
    new.add_argument("--predict", required=True, help="the effect you expect")
    new.add_argument("--stage", choices=ALL_STAGE_NAMES, required=True)
    new.add_argument("--mode", choices=MODES, default=MODES[0])
    new.add_argument("--car", choices=tuple(CARS), default=DEFAULT_CAR)
    new.add_argument("--dr", action="store_true", help="the evals use domain randomization")
    new.add_argument("--seed", type=int, required=True, help="the first eval seed")
    new.add_argument("--episodes", type=int, required=True)
    new.add_argument(
        "--arm",
        nargs="+",
        action="append",
        required=True,
        metavar=("NAME", "SEED"),
        help="a name and its training seeds, none for a fixed controller; repeat per arm",
    )
    new.add_argument(
        "--check",
        nargs="+",
        action="append",
        required=True,
        metavar="KEY=VALUE",
        help=f"one check of the pass rule, with {', '.join(CHECK_KEYS)}; repeat per check",
    )
    end = commands.add_parser("finish", help="judge a started idea on its batches")
    end.add_argument("name")
    end.add_argument(
        "--runs",
        nargs="+",
        action="append",
        required=True,
        metavar=("ARM", "RUNS"),
        help="an arm and its runs tables in training-seed order; repeat per arm",
    )
    end.add_argument("--root", type=Path, help="overrides configs/run_storage.toml's root")
    end.add_argument("--mlflow", type=Path, metavar="DIR", help="default: mlruns/ in the repo")
    commands.add_parser("list", help="every idea, newest first")
    return parser


def start_command(args: argparse.Namespace, repo: Path) -> None:
    arms = named(args.arm, "--arm")
    plan = Plan(
        idea=args.idea,
        prediction=args.predict,
        started_utc=datetime.now(UTC).isoformat(timespec="seconds"),
        stage=args.stage,
        mode=args.mode,
        car=args.car,
        randomized=args.dr,
        first_seed=args.seed,
        episodes=args.episodes,
        arms={name: whole_numbers(seeds, f"arm {name}") for name, seeds in arms.items()},
        checks=[parse_check(words) for words in args.check],
    )
    path = start(args.name, plan, repo)
    log.info(f"wrote {path}\ncommit it before any scored run")


def finish_command(args: argparse.Namespace, repo: Path) -> None:
    if args.mlflow is not None and not (args.mlflow / "mlflow.db").is_file():
        raise ValueError(f"{args.mlflow} has no MLflow store")
    runs = named(args.runs, "--runs")
    record = finish(
        args.name,
        {arm: [Path(file) for file in files] for arm, files in runs.items()},
        load_storage(root=args.root),
        (args.mlflow or DEFAULT_STORE_DIR).resolve(),
        repo,
    )
    log.info(describe(args.name, record))


def main(argv: list[str] | None = None, repo: Path = REPO_ROOT) -> None:
    """The command line (see the module docstring)."""
    parser = parser_with_commands()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        if args.command == "start":
            start_command(args, repo)
        elif args.command == "finish":
            finish_command(args, repo)
        else:
            print(listing(repo))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

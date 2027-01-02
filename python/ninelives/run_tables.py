"""Builds the Parquet tables of one eval batch (docs/run-analysis.md).

    python -m ninelives.run_tables results/mujoco/eval_pd_A_realistic.json
    ... --recordings <folder>   # the folder `eval --record` wrote for that report

Writes `tables/runs/<batch>.parquet`, one row per run of the report, and
`tables/samples/<batch>.parquet`, every recorded step, under the storage root
(configs/run_storage.toml), and prints the batch's landings and clean landings. The batch
id comes from the report's and the recordings' contents, and a batch that exists is never
written again.
"""

import argparse
import hashlib
import json
import logging
import os
import re
import secrets
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from ninelives import fingerprint
from ninelives.clean_landing import Limits, count_landings, count_text, is_clean, load_limits
from ninelives.recording import EARLIER_DEFAULTS, SCHEMA_VERSION, fingerprint_text
from ninelives.replay_recording import Run, read_run
from ninelives.run_measures import car_facts, flown_inputs, measure_run
from ninelives.run_samples import sample_rows
from ninelives.run_schema import (
    HEADER_COLUMNS,
    OPTIONAL_HEADER_COLUMNS,
    RESULT_COLUMNS,
    arrow_schema,
)
from ninelives.run_storage import RunStorage, load_storage
from ninelives.sim_config import DEFAULT_CAR, REPO_ROOT

log = logging.getLogger(__name__)

# "Report the landing speed of the landing, not of the start drop" (docs/DECISIONS.md).
LANDING_FIX = "e2939da67cc49791f37697f9d85f91939709212a"
# Runs in one row group of `samples`: few enough to bound memory, and seeds are in order,
# so a query for one seed skips the other groups.
RUNS_PER_ROW_GROUP = 50
RECORDING_NAME = re.compile(r"seed_(\d+)\.mcap")


def read_report(path: Path) -> dict[str, Any]:
    """A MuJoCo eval's report, refusing anything that lacks what the tables hold."""
    try:
        report = json.loads(path.read_text())
        simulator = report.get("simulator", "rapier")
        if simulator != "mujoco":
            raise ValueError(f"{path} is a {simulator} report; only MuJoCo runs are tabled")
        if report.get("boost"):
            raise ValueError(f"{path} held Boost, which the tables do not record")
        if report.get("air"):
            raise ValueError(f"{path} flew another air model, which the tables do not record")
        if report.get("outside_forces"):
            raise ValueError(f"{path} flew outside forces, which the tables do not record")
        report.setdefault("car", DEFAULT_CAR)
        fingerprint.from_report(report)  # Refuses a damaged one.
        rows = report["episodes"]
        if any(row.get("simulator_fault") for row in rows):
            raise ValueError(f"{path} has runs MuJoCo broke, which the tables do not record")
        missing = {name for name, _ in HEADER_COLUMNS if name not in report}
        for row in rows:
            missing |= {name for name, _ in (*RESULT_COLUMNS, ("seed", "")) if name not in row}
        seeds = [row["seed"] for row in rows] if not missing else []
        facts = report.get("run_facts")
        if seeds and facts is not None and [run["seed"] for run in facts] != seeds:
            raise ValueError(f"{path}: run_facts does not list the episodes' seeds in order")
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as error:
        raise ValueError(f"{path} is not an eval report: {error!r}") from error
    if missing:
        raise ValueError(f"{path} lacks {', '.join(sorted(missing))}; rerun the eval")
    if not rows or len(set(seeds)) != len(seeds):
        raise ValueError(f"{path} must hold each seed once and at least one run")
    return report


def recording_files(folder: Path, report: dict[str, Any]) -> dict[int, Path]:
    """The complete recordings in `folder` by seed, all of which the report must hold."""
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder")
    if any(folder.glob("*.partial")):
        raise ValueError(f"{folder} holds unfinished recordings (.partial)")
    files = {}
    for path in folder.glob("*.mcap"):
        name = RECORDING_NAME.fullmatch(path.name)
        if name is None:
            raise ValueError(f"{path} is not named seed_<n>.mcap")
        files[int(name[1])] = path
    if not files:
        raise ValueError(f"{folder} holds no recordings")
    outside = sorted(set(files) - {row["seed"] for row in report["episodes"]})
    if outside:
        raise ValueError(f"{folder} has seeds {outside[:5]} that the report does not")
    return dict(sorted(files.items()))


def checked_run(path: Path, report: dict[str, Any], row: dict[str, Any]) -> Run:
    """The recording of `row`'s run, refusing one made by another eval."""
    run = read_run(path)
    expected = {
        "schema_version": SCHEMA_VERSION,
        "seed": str(row["seed"]),
        "widened": json.dumps(report["widened"]),
        "randomized": json.dumps(report["randomized"]),
        "car": report["car"],
        "policy_hash": report["policy_hash"] or "none",
        "boost": "false",
        fingerprint.KEY: fingerprint_text(report),
        **{
            key: report[key]
            for key in (
                "controller",
                "stage",
                "mode",
                "controller_config_hash",
                "physics_hash",
                "car_model_hash",
                "mujoco_version",
                "git_sha",
            )
        },
    }
    if "scenarios_hash" in report:
        expected["generator_config_hash"] = report["scenarios_hash"]
    if "randomize_mode" in report:
        expected["randomize_mode"] = json.dumps(report["randomize_mode"])
    metadata = {**EARLIER_DEFAULTS, **run.metadata}
    differing = [key for key, value in expected.items() if metadata[key] != value]
    if json.loads(metadata["outside_forces"])["strength"] != 0:
        differing.append("outside_forces")
    if json.loads(run.metadata["result"]) != row:
        differing.append("result")
    if differing:
        raise ValueError(f"{path} differs from the report in {', '.join(differing)}")
    return run


def landing_fix_mark(git_sha: str, repo: Path = REPO_ROOT, fix: str = LANDING_FIX) -> bool | None:
    """True if the commit `git_sha` is from before `fix`, that is, does not contain it;
    None if this checkout cannot tell. A "-dirty" commit counts as its commit."""
    commit = git_sha.removesuffix("-dirty")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None
    try:
        found = subprocess.run(
            ["git", "merge-base", "--is-ancestor", fix, commit], cwd=repo, capture_output=True
        )
    except FileNotFoundError:  # no git on this machine
        return None
    # 0: an ancestor. 1: not one. Anything else: git does not know a commit.
    return {0: False, 1: True}.get(found.returncode)


def batch_id_of(report: dict[str, Any], checksums: dict[int, str]) -> str:
    """A batch's name, from what it holds: the report and each recording's checksum."""
    content = json.dumps([report, sorted(checksums.items())], sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()[:16]


def file_sha256(path: Path) -> str:
    """The file's SHA-256 in hex."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def run_row(
    batch_id: str,
    report: dict[str, Any],
    row: dict[str, Any],
    recorded: dict[str, str | None],
    limits: Limits,
) -> dict[str, Any]:
    """A `runs` row; `recorded` holds what only a recorded run has."""
    # Filled here, not in `read_report`: a report without one keeps its batch id.
    flown = fingerprint.from_report(report)
    return {
        "batch_id": batch_id,
        "seed": row["seed"],
        **{name: report[name] for name, _ in HEADER_COLUMNS},
        **{name: report.get(name) for name, _ in OPTIONAL_HEADER_COLUMNS},
        "physics_fingerprint": fingerprint.NO_FINGERPRINT if flown is None else flown.hash,
        "physics_fingerprint_platform": (
            fingerprint.NO_FINGERPRINT if flown is None else flown.platform
        ),
        **{name: row[name] for name, _ in RESULT_COLUMNS},
        "body_touched": row.get("body_touched"),
        "clean_landing": is_clean(row, limits),
        "generator_config_hash": report.get("scenarios_hash"),
        "mcap_path": None,
        "mcap_sha256": None,
        **recorded,
    }


def fact_columns(report: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """Each run's `FACT_COLUMNS` by seed; none for a report without `run_facts`."""
    return {
        run["seed"]: {
            "landing_step": run["landing_step"],
            "closing_speed_m_s": run["closing_speed_m_s"],
            **{f"situation_{name}": met for name, met in run["situations"].items()},
        }
        for run in report.get("run_facts", ())
    }


def arrow_table(table: str, rows: list[dict[str, Any]]) -> pa.Table:
    """`rows` as an Arrow table with `table`'s schema."""
    try:
        return pa.Table.from_pylist(rows, schema=arrow_schema(table))
    except (pa.ArrowException, TypeError) as error:
        raise ValueError(f"a value does not fit the {table} table: {error}") from error


def write_samples(
    target: Path,
    batch_id: str,
    report: dict[str, Any],
    files: dict[int, Path],
    storage: RunStorage,
    checksums: dict[int, str],
) -> dict[int, dict[str, Any]]:
    """Writes every recorded step to `target`, holding a few runs at a time; returns what
    each recorded run adds to its `runs` row."""
    rows_by_seed = {row["seed"]: row for row in report["episodes"]}
    facts_by_seed = fact_columns(report)
    inputs = flown_inputs(report["car"], report["physics_hash"]) if files else None
    if files and inputs is None:
        log.warning(
            f"the {report['car']} car's files changed since these runs, so the measures "
            "that need them are left empty"
        )
    recorded = {}
    seeds = list(files)
    with pq.ParquetWriter(target, arrow_schema("samples"), compression="zstd") as writer:
        for start in range(0, len(seeds), RUNS_PER_ROW_GROUP):
            samples = []
            for seed in seeds[start : start + RUNS_PER_ROW_GROUP]:
                run = checked_run(files[seed], report, rows_by_seed[seed])
                try:
                    steps = sample_rows(run, batch_id, seed)
                except ValueError as error:
                    raise ValueError(f"{files[seed]}: {error}") from error
                samples += steps
                drawn = json.loads(run.metadata["drawn"]) if report["randomized"] else None
                car = None if inputs is None else car_facts(inputs, report["mode"], drawn)
                landing_step = facts_by_seed.get(seed, {}).get("landing_step")
                recorded[seed] = {
                    **measure_run(steps, car, landing_step, report["controller"] == "hybrid"),
                    "generator_config_hash": run.metadata["generator_config_hash"],
                    "mcap_path": files[seed].resolve().relative_to(storage.root).as_posix(),
                    "mcap_sha256": checksums[seed],
                }
            writer.write_table(arrow_table("samples", samples))
    return recorded


@contextmanager
def staged(target: Path) -> Iterator[Path]:
    """A temporary file beside `target`, removed on the way out. `publish` gives its
    contents the final name."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # The leading dot keeps readers of the folder from seeing a half-written table.
    temporary = target.with_name(f".{target.stem}.{secrets.token_hex(8)}.tmp")
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def publish(temporary: Path, target: Path) -> None:
    """Names `temporary` as `target` in one step that fails if `target` exists."""
    try:
        os.link(temporary, target)
    except FileExistsError:
        raise ValueError(f"{target} exists; a batch is never overwritten") from None


def build_tables(
    report_path: Path, recordings: Path | None, storage: RunStorage
) -> tuple[Path, Path]:
    """Writes the report's `runs` and `samples` files and returns their paths. Raises
    ValueError, having written nothing, if the inputs do not belong together or the batch
    exists."""
    report = read_report(report_path)
    files = {} if recordings is None else recording_files(recordings, report)
    outside = [path for path in files.values() if not path.resolve().is_relative_to(storage.root)]
    if outside:
        raise ValueError(f"{outside[0]} is outside {storage.root}; record there or set the root")
    checksums = {seed: file_sha256(path) for seed, path in files.items()}
    batch_id = batch_id_of(report, checksums)
    runs_path, samples_path = (
        storage.tables / table / f"{batch_id}.parquet" for table in ("runs", "samples")
    )
    for path in (runs_path, samples_path):
        if path.exists():
            raise ValueError(f"{path} exists; a batch is never overwritten")
    with staged(samples_path) as samples_file, staged(runs_path) as runs_file:
        recorded = write_samples(samples_file, batch_id, report, files, storage, checksums)
        before_fix = landing_fix_mark(report["git_sha"])
        limits = load_limits()
        facts = fact_columns(report)
        runs = [
            run_row(batch_id, report, row, recorded.get(row["seed"], {}), limits)
            | facts.get(row["seed"], {})
            | {"before_landing_fix": before_fix}
            for row in report["episodes"]
        ]
        pq.write_table(arrow_table("runs", runs), runs_file, compression="zstd")
        # `runs` last: a batch with a `runs` file is complete.
        publish(samples_file, samples_path)
        try:
            publish(runs_file, runs_path)
        except BaseException:
            samples_path.unlink()
            raise
    return runs_path, samples_path


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Build the Parquet tables of an eval batch.")
    parser.add_argument("report", type=Path, help="a MuJoCo eval's results file (.json)")
    parser.add_argument("--recordings", type=Path, help="the folder its MCAP files are in")
    parser.add_argument("--root", type=Path, help="overrides configs/run_storage.toml's root")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        storage = load_storage(root=args.root)
        runs_path, samples_path = build_tables(args.report, args.recordings, storage)
        counts = count_landings(pq.read_table(runs_path).to_pylist(), load_limits())
    except (OSError, ValueError) as error:
        parser.error(str(error))
    log.info(f"wrote {runs_path}\nwrote {samples_path}\n{count_text(counts)}")


if __name__ == "__main__":
    main()

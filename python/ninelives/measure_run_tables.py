"""Compares three ways of searching recorded runs (docs/run-analysis.md).

    python -m ninelives.measure_run_tables

Records the PD eval on stage A, then compares reading the MCAP files directly, Parquet
tables with every step (`ninelives.run_tables`, what the project uses) and Parquet tables
with a summary per run plus every step of the failed runs only (a prototype kept here).
For each: size, build time and three questions, every repeat in a fresh process. The files
have just been written, so the operating system's cache is warm. The result, with machine
details, goes to results/run_tables.json. Everything else is in a temporary folder.
"""

import argparse
import json
import logging
import math
import statistics
import tempfile
import time
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from mcap.reader import make_reader
from mcap_protobuf.decoder import DecoderFactory

from ninelives.eval import evaluate, positive_int, write_report
from ninelives.measure_speed import machine_details, run_in_fresh_process
from ninelives.provenance import git_sha
from ninelives.recording import RecordRequest
from ninelives.run_samples import sample_rows
from ninelives.run_storage import RunStorage
from ninelives.run_tables import (
    arrow_table,
    build_tables,
    checked_run,
    landing_fix_mark,
    read_report,
    recording_files,
    run_row,
)
from ninelives.sim_config import REPO_ROOT

log = logging.getLogger(__name__)

LAYOUTS = ("mcap", "parquet_every_step", "parquet_summaries")
QUESTIONS = ("pass_rate", "peak_speed_over_every_step", "one_runs_height_over_time")
LIMITS = {
    "parquet_summaries": {
        "peak_speed_over_every_step": "only because peak speed was chosen before the build; "
        "a peak of any other signal needs a rebuild from the MCAP files",
        "one_runs_height_over_time": "only for a failed run; it cannot answer this for a "
        "run that passed",
    }
}


def layout_folder(root: Path, layout: str) -> Path:
    """Where a layout's files are under the measurement's root."""
    return root / {"mcap": "recordings", "parquet_every_step": "tables"}.get(layout, layout)


def size_of(folder: Path) -> int:
    """The bytes of every file below `folder`."""
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


def record(root: Path, episodes: int) -> None:
    """The eval whose report and recordings every layout reads."""
    request = RecordRequest("all", root / "recordings")
    report = evaluate("pd", "A", "realistic", episodes, 0, simulator="mujoco", record=request)
    write_report(report, root / "report")


def summary_of(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """What the summary layout keeps of every run."""
    forces = [
        math.hypot(contact["force_x_n"], contact["force_y_n"], contact["force_z_n"])
        for row in samples
        for contact in row["contacts"]
    ]
    return {
        "seed": samples[0]["seed"],
        "steps": len(samples),
        "peak_speed_m_s": max(
            math.sqrt(sum(row[f"linear_velocity_{axis}_m_s"] ** 2 for axis in "xyz"))
            for row in samples
        ),
        "peak_height_m": max(row["position_y_m"] for row in samples),
        "peak_contact_force_n": max(forces, default=0.0),
        "lowest_air_kg": min(row["air_kg"] for row in samples),
    }


def build_summaries(report_path: Path, recordings: Path, folder: Path) -> None:
    """The prototype layout: `runs`, `summaries`, and `samples` of the failed runs."""
    report = read_report(report_path)
    files = recording_files(recordings, report)
    rows = {row["seed"]: row for row in report["episodes"]}
    before_fix = landing_fix_mark(report["git_sha"])
    runs, summaries, chosen = [], [], []
    for seed, path in files.items():
        run = checked_run(path, report, rows[seed])
        samples = sample_rows(run, "prototype", seed)
        summaries.append(summary_of(samples))
        if not rows[seed]["success"]:
            chosen += samples
        recorded = {"before_landing_fix": before_fix, "mcap_path": str(path)}
        runs.append(run_row("prototype", report, rows[seed], recorded))
    folder.mkdir()
    pq.write_table(arrow_table("runs", runs), folder / "runs.parquet", compression="zstd")
    pq.write_table(pa.Table.from_pylist(summaries), folder / "summaries.parquet")
    pq.write_table(arrow_table("samples", chosen), folder / "samples.parquet", compression="zstd")


def time_build(layout: str, root: Path) -> float:
    """Seconds to build a Parquet layout under `root`, where none may exist yet. Call it in
    a fresh process."""
    report = root / "report" / "eval_pd_A_realistic.json"
    start = time.perf_counter()
    if layout == "parquet_every_step":
        build_tables(report, root / "recordings", RunStorage(root, limit_bytes=1))
    else:
        build_summaries(report, root / "recordings", root / layout)
    return time.perf_counter() - start


def mcap_messages(path: Path, topic: str) -> list[tuple[int, Any]]:
    """One topic's (step, message) pairs, from the official reader."""
    with path.open("rb") as file:
        reader = make_reader(file, decoder_factories=[DecoderFactory()])
        return [
            (message.sequence, decoded)
            for _, _, message, decoded in reader.iter_decoded_messages(topics=[topic])
        ]


def mcap_pass_rate(root: Path, seed: int) -> float:
    """The pass rate from each file's metadata."""
    successes = []
    for path in (root / "recordings").glob("*.mcap"):
        with path.open("rb") as file:
            (metadata,) = make_reader(file).iter_metadata()
        successes.append(json.loads(metadata.metadata["result"])["success"])
    return sum(successes) / len(successes)


def mcap_peak_speed(root: Path, seed: int) -> float:
    """The highest speed at any step of any file."""
    return max(
        math.sqrt(sum(getattr(velocity.linear_m_s, axis) ** 2 for axis in "xyz"))
        for path in (root / "recordings").glob("*.mcap")
        for _, velocity in mcap_messages(path, "/car/velocity")
    )


def mcap_height(root: Path, seed: int) -> list[list[float]]:
    """One run's [step, height] pairs."""
    path = root / "recordings" / f"seed_{seed}.mcap"
    return [[step, pose.translation.y] for step, pose in mcap_messages(path, "/tf")]


def query(root: Path, layout: str, table: str, sql: str) -> list[tuple[Any, ...]]:
    """`sql` over one table of a Parquet layout, named `t` in it."""
    folder = layout_folder(root, layout)
    files = f"{table}/*.parquet" if layout == "parquet_every_step" else f"{table}.parquet"
    source = f"read_parquet('{folder / files}')"
    with duckdb.connect() as connection:
        return connection.execute(sql.replace("FROM t", f"FROM {source}")).fetchall()


def parquet_answer(root: Path, layout: str, question: str, seed: int) -> Any:  # noqa: ANN401
    """A question's answer from a Parquet layout."""
    if question == "pass_rate":
        return query(root, layout, "runs", "SELECT avg(success::int) FROM t")[0][0]
    if question == "one_runs_height_over_time":
        sql = f"SELECT step, position_y_m FROM t WHERE seed = {seed} ORDER BY step"
        return [list(row) for row in query(root, layout, "samples", sql)]
    if layout == "parquet_summaries":
        return query(root, layout, "summaries", "SELECT max(peak_speed_m_s) FROM t")[0][0]
    speed = "sqrt(" + " + ".join(f"pow(linear_velocity_{axis}_m_s, 2)" for axis in "xyz") + ")"
    return query(root, layout, "samples", f"SELECT max({speed}) FROM t")[0][0]


MCAP_ANSWERS: dict[str, Callable[[Path, int], Any]] = dict(
    zip(QUESTIONS, (mcap_pass_rate, mcap_peak_speed, mcap_height), strict=True)
)


def time_question(layout: str, question: str, root: Path, seed: int) -> dict[str, Any]:
    """One answer and the seconds it took, imports not counted. Call it in a fresh
    process."""
    start = time.perf_counter()
    if layout == "mcap":
        answer = MCAP_ANSWERS[question](root, seed)
    else:
        answer = parquet_answer(root, layout, question, seed)
    return {"seconds": time.perf_counter() - start, "answer": answer}


def timings(seconds: list[float]) -> dict[str, Any]:
    """The repeats and their median."""
    return {"median_seconds": statistics.median(seconds), "seconds": seconds}


def measure_builds(root: Path, repeats: int) -> dict[str, dict[str, Any]]:
    """Each layout's build time and size; the last build stays for the questions."""
    layouts: dict[str, dict[str, Any]] = {"mcap": {"bytes": size_of(root / "recordings")}}
    for layout in LAYOUTS[1:]:
        seconds = []
        for repeat in range(repeats):
            if repeat:
                for path in layout_folder(root, layout).rglob("*.parquet"):
                    path.unlink()
                if layout == "parquet_summaries":
                    layout_folder(root, layout).rmdir()
            seconds.append(run_in_fresh_process(time_build, layout, root))
            log.info(f"build {layout}, repeat {repeat + 1}: {seconds[-1]:.1f} s")
        layouts[layout] = {
            "bytes": size_of(layout_folder(root, layout)),
            "build": timings(seconds),
        }
    return layouts


def measure_question(root: Path, question: str, seed: int, repeats: int) -> dict[str, Any]:
    """Every layout's times for one question. Stops if the layouts answer differently."""
    results, answers = {}, {}
    for layout in LAYOUTS:
        runs = [
            run_in_fresh_process(time_question, layout, question, root, seed)
            for _ in range(repeats)
        ]
        answers[layout] = runs[0]["answer"]
        results[layout] = timings([run["seconds"] for run in runs])
        log.info(f"{question}, {layout}: {results[layout]['median_seconds']:.3f} s")
    for layout in LAYOUTS[1:]:
        # A peak computed in SQL and one computed in Python may differ in the last bit.
        if question == "peak_speed_over_every_step":
            same = math.isclose(answers[layout], answers["mcap"], rel_tol=1e-12)
        else:
            same = answers[layout] == answers["mcap"]
        if not same:
            raise RuntimeError(f"{question}: {layout} and mcap give different answers")
    return results


def measure(episodes: int, repeats: int) -> dict[str, Any]:
    """The whole comparison, as written to results/run_tables.json."""
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        # Read before the work, so that the load average is the one it started with.
        machine = machine_details()
        record(root, episodes)
        report = read_report(root / "report" / "eval_pd_A_realistic.json")
        # The question about one run uses the first failed one, which every layout holds.
        seed = next(row["seed"] for row in report["episodes"] if not row["success"])
        layouts = measure_builds(root, repeats)
        questions = {
            question: measure_question(root, question, seed, repeats) for question in QUESTIONS
        }
        return {
            "what": f"PD eval, stage A, realistic, {episodes} recorded runs on MuJoCo",
            "git_sha": git_sha(),
            "machine": {
                **machine,
                "duckdb": version("duckdb"),
                "pyarrow": version("pyarrow"),
            },
            "file_cache": "warm: every file had just been written",
            "repeats": repeats,
            "failed_runs": sum(not row["success"] for row in report["episodes"]),
            "seed_of_the_one_run": seed,
            "layouts": layouts,
            "questions": questions,
            "limits": LIMITS,
        }


def main(argv: list[str] | None = None) -> None:
    """The command line (see the module docstring)."""
    parser = argparse.ArgumentParser(description="Compare ways of searching recorded runs.")
    parser.add_argument("--episodes", type=positive_int, default=1000)
    parser.add_argument("--repeats", type=positive_int, default=5)
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "results/run_tables.json")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args.out.write_text(json.dumps(measure(args.episodes, args.repeats), indent=2) + "\n")
    log.info(f"wrote {args.out}")


if __name__ == "__main__":
    main()

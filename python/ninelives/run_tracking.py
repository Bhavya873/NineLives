"""Tracks one training run in a local MLflow store (`train --mlflow`, SPEC §9.13).

The store is `<dir>/mlflow.db` (SQLite) plus `<dir>/artifacts/`. train, export and
promote import this module only when they need the store: MLflow is optional. `RunTracker`
wraps the whole run, so a run that fails is marked failed; `--resume` reopens the run named
in `runs/<id>/mlflow_run_id`.
"""

import argparse
import json
import logging
import numbers
import shutil
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

from mlflow import MlflowClient
from mlflow.entities import Metric, Param, Run
from mlflow.exceptions import MlflowException
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.logger import KVWriter

from ninelives.eval import evaluate, write_report
from ninelives.export import export_policy
from ninelives.model_registry import register_policy
from ninelives.onnx_policy import write_onnx
from ninelives.play_moments import MomentFile, trained_on_moments
from ninelives.provenance import provenance
from ninelives.run_files import RunState, load_model_and_normalizer
from ninelives.saved_settings import (
    SETTINGS_FILE,
    copy_toml_configs,
    saved_text,
    settings_hash,
    start_record,
)
from ninelives.sim_config import load_sim_config
from ninelives.train_config import TrainConfig, config_fields

log = logging.getLogger(__name__)

EXPERIMENT = "ninelives"
RUN_ID_FILE = "mlflow_run_id"
ERROR_TAG_MAX_CHARS = 500


class RunTracker:
    """The MLflow side of one `train` call, used as a context manager around it."""

    def __init__(
        self,
        args: argparse.Namespace,
        config: TrainConfig,
        run_dir: Path,
        moments: MomentFile | None = None,
    ) -> None:
        """Opens the store and, on --resume, finds the run to continue. Exits with a
        message, before anything is trained, if this run cannot be tracked."""
        check_can_track(config)
        self.args = args
        self.config = config
        self.run_dir = run_dir
        self.moments = moments
        self.store = args.mlflow.resolve()
        self.client, self.experiment_id = open_store(self.store)
        self.resumed = find_resumed_run(self.client, run_dir) if args.resume else None
        self.state: RunState | None = None

    def __enter__(self) -> "RunTracker":
        """Creates the MLflow run, or marks the resumed one as running again. A failure
        here still closes the run, since `__exit__` is not called for it."""
        self.started_at = time.monotonic()
        sim_config = load_sim_config(
            self.config.mode, self.config.stages[0], inputs=self.config.inputs
        )
        self.code_version = provenance(sim_config, None)
        del self.code_version["policy_hash"]
        if self.moments is not None:
            self.code_version.update(self.moments.record())
        if self.resumed is None:
            run = self.client.create_run(self.experiment_id, run_name=self.args.run_id)
            self.wall_seconds_before = 0.0
        else:
            run = self.resumed
            self.wall_seconds_before = run.data.metrics.get("wall_seconds", 0.0)
        self.run_id = run.info.run_id
        try:
            if self.resumed is None:
                self.log_settings()
            else:
                self.reopen_run(self.resumed)
        except BaseException as error:
            self.__exit__(type(error), error, error.__traceback__)
            raise
        return self

    def __exit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Records the wall time and how the run ended; an error carries on to the caller."""
        if error is None:
            self.close_run("FINISHED")
            return
        try:
            if isinstance(error, KeyboardInterrupt):
                self.close_run("KILLED")
            else:
                message = f"{type(error).__name__}: {error}"[:ERROR_TAG_MAX_CHARS]
                self.client.set_tag(self.run_id, "error", message)
                self.close_run("FAILED")
        except (MlflowException, OSError) as tracking_error:
            # The training error matters more than this one, so it is the one raised.
            log.warning(f"MLflow could not record how the run ended: {tracking_error}")

    def log_settings(self) -> None:
        """Saves the settings and code version of the run's first start as params."""
        settings = self.settings_and_version()
        if self.args.init_from is not None:
            settings["init_from"] = str(self.args.init_from)
            settings["keep_curriculum"] = self.args.keep_curriculum
        params = [Param(name, value) for name, value in flattened(settings).items()]
        self.client.log_batch(self.run_id, params=params)

    def settings_and_version(self) -> dict[str, Any]:
        """The run's settings, their hash and the code version. The simulator texts are
        logged as the settings file, not here."""
        return {
            **config_fields(self.config),
            "settings_hash": settings_hash(self.config),
            **self.code_version,
        }

    def reopen_run(self, run: Run) -> None:
        """Continues `run`. Its params stay those of its first start; the tags describing
        how the last chunk ended are dropped."""
        self.client.update_run(self.run_id, status="RUNNING")
        for tag in ("error", "outcome", "exported_checkpoint"):
            if tag in run.data.tags:
                self.client.delete_tag(self.run_id, tag)

    def model_ready(self, state: RunState) -> None:
        """Call once the model exists: saves this start's config files and writes the
        MLflow run id into the run folder, where `--resume` looks for it."""
        self.state = state
        self.metrics = MetricWriterCallback(MetricWriter(self.client, self.run_id))
        (self.run_dir / RUN_ID_FILE).write_text(self.run_id + "\n")
        log.info(f"MLflow run {self.run_id}")
        with tempfile.TemporaryDirectory() as folder:
            start = Path(folder)
            shutil.copy(self.args.config, start / "config.yaml")
            copy_toml_configs(start / "configs")
            record = start_record(self.config, self.args.init_from, self.args.keep_curriculum)
            (start / SETTINGS_FILE).write_text(saved_text(self.config, record))
            settings = self.settings_and_version()
            (start / "settings.json").write_text(json.dumps(settings, indent=2))
            # The time keeps starts apart: a chunk that dies before its first checkpoint
            # leaves the next resume at the same step.
            started = f"{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}"
            self.client.log_artifacts(self.run_id, folder, f"starts/{state.steps}-{started}")

    def callbacks(self) -> list[BaseCallback]:
        """The training callbacks tracking adds."""
        return [self.metrics]

    def save_results(self) -> None:
        """Call after training: logs the numbers SB3 had not dumped yet, then saves the
        best (else latest) policy as JSON and ONNX, and an eval report of it per stage on
        the validation seeds. That policy is also registered as a model version."""
        self.metrics.write_undumped()
        checkpoint = self.run_dir / "best"
        if not checkpoint.is_dir():
            checkpoint = self.run_dir / "latest"
        model, normalizer = load_model_and_normalizer(checkpoint)
        policy_json = json.dumps(export_policy(model, normalizer, self.args.run_id))
        controller = "hybrid" if self.config.controller == "hybrid" else "ai"
        with tempfile.TemporaryDirectory() as folder:
            results = Path(folder)
            (results / "policy").mkdir()
            (results / "policy" / "policy.json").write_text(policy_json)
            write_onnx(policy_json, results / "policy" / "policy.onnx")
            for stage in self.config.stages:
                report = evaluate(
                    controller,
                    stage,
                    self.config.mode,
                    self.config.eval_episodes,
                    self.config.eval_seed,
                    policy_json=policy_json,
                    simulator=self.config.simulator,
                    inputs=self.config.inputs,
                )
                write_report(report, results / "eval")
            self.client.log_artifacts(self.run_id, folder)
        self.client.set_tag(self.run_id, "exported_checkpoint", checkpoint.name)
        trained_on_play = trained_on_moments(self.run_dir)
        register_policy(self.client, self.store, policy_json, self.run_id, trained_on_play)

    def close_run(self, status: str) -> None:
        """Logs the run's total wall time and sets its final status."""
        wall_seconds = self.wall_seconds_before + time.monotonic() - self.started_at
        # A fixed step: MLflow reports the value at the highest step, and a resume can go
        # back to an earlier training step.
        self.client.log_metric(self.run_id, "wall_seconds", wall_seconds, step=0)
        if status == "FINISHED" and self.state is not None:
            done = self.state.steps >= self.config.total_steps
            self.client.set_tag(self.run_id, "outcome", "completed" if done else "stopped_early")
        self.client.set_terminated(self.run_id, status)


class MetricWriter(KVWriter):
    """An SB3 logger output that sends each dump's numbers to one MLflow run."""

    def __init__(self, client: MlflowClient, run_id: str) -> None:
        self.client = client
        self.run_id = run_id

    def write(
        self, key_values: dict[str, Any], key_excluded: dict[str, Any], step: int = 0
    ) -> None:
        """Logs the numeric values of one dump at `step` (environment steps). A failed
        write is reported and training carries on."""
        now_ms = int(time.time() * 1000)
        metrics = [
            Metric(name, float(value), now_ms, step)
            for name, value in key_values.items()
            if isinstance(value, numbers.Real)
        ]
        try:
            self.client.log_batch(self.run_id, metrics=metrics)
        except (MlflowException, OSError) as error:
            log.warning(f"MLflow missed the metrics at step {step}: {error}")

    def close(self) -> None:
        """Nothing to close: the client holds no open file."""


class MetricWriterCallback(BaseCallback):
    """Adds `writer` to the SB3 logger, which exists only once learn() has started."""

    def __init__(self, writer: MetricWriter) -> None:
        super().__init__()
        self.writer = writer
        self.learning = False

    def _on_training_start(self) -> None:
        self.logger.output_formats.append(self.writer)
        self.learning = True

    def write_undumped(self) -> None:
        """Logs what was recorded after SB3's last dump: the last update's `train/`
        numbers and, if training stopped mid-rollout, that rollout's `eval/` scores."""
        if not self.learning:
            return
        self.writer.write(
            self.logger.name_to_value, self.logger.name_to_excluded, self.model.num_timesteps
        )

    def _on_step(self) -> bool:
        return True


def check_can_track(config: TrainConfig) -> None:
    """Exits if the run's policy could not be saved and scored the way tracking does."""
    if config.residual is not None:
        raise SystemExit(
            "--mlflow cannot be used with a residual config: its policy only corrects PD, "
            "so it cannot be exported to ONNX or scored alone"
        )
    if config.ppo.activation != "tanh":
        raise SystemExit("--mlflow needs ppo.activation: tanh, the only one export supports")


def open_store(folder: Path) -> tuple[MlflowClient, str]:
    """A client for the store in `folder`, created if needed, and its experiment id."""
    # SQLite URIs read `?` as a query and MLflow decodes `%`: both would move the store.
    if any(mark in str(folder) for mark in "?%"):
        raise SystemExit(f"the --mlflow folder {folder} must not contain '?' or '%'")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        uri = f"sqlite:///{folder / 'mlflow.db'}"
        # Both named, or MLFLOW_REGISTRY_URI could send the models to another server.
        client = MlflowClient(tracking_uri=uri, registry_uri=uri)
        experiment = client.get_experiment_by_name(EXPERIMENT)
        if experiment is not None:
            return client, experiment.experiment_id
        artifacts = (folder / "artifacts").as_uri()
        return client, client.create_experiment(EXPERIMENT, artifact_location=artifacts)
    except (MlflowException, OSError) as error:
        raise SystemExit(f"cannot use {folder} as the MLflow folder: {error}") from error


def find_resumed_run(client: MlflowClient, run_dir: Path) -> Run:
    """The MLflow run that `run_dir` was tracked in; exits if there is none, so a resume
    never starts a second one."""
    id_file = run_dir / RUN_ID_FILE
    if not id_file.is_file():
        raise SystemExit(
            f"{id_file} does not exist: this run was not tracked from its start. "
            "Resume it without --mlflow"
        )
    run_id = id_file.read_text().strip()
    try:
        run = client.get_run(run_id)
    except MlflowException as error:
        raise SystemExit(
            f"MLflow run {run_id} is not in this store; pass the --mlflow folder the run "
            f"started with ({error})"
        ) from error
    if run.info.lifecycle_stage != "active":
        raise SystemExit(f"MLflow run {run_id} was deleted; restore it or drop --mlflow")
    return run


def linked_run_id(client: MlflowClient, run_dir: Path) -> str | None:
    """The id of the MLflow run `run_dir` was tracked in, or None if it was not tracked."""
    if not (run_dir / RUN_ID_FILE).is_file():
        return None
    return find_resumed_run(client, run_dir).info.run_id


def register_export(
    client: MlflowClient,
    store: Path,
    policy_json: str,
    run_id: str | None,
    trained_on_play_moments: bool | None,
) -> None:
    """`register_policy` for the export command: exits with a message if it fails."""
    try:
        register_policy(client, store, policy_json, run_id, trained_on_play_moments)
    except (MlflowException, OSError, ValueError) as error:
        raise SystemExit(f"the policy was exported but not registered: {error}") from error


def flattened(settings: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Nested settings as MLflow params: `ppo.n_envs` for a nested key, JSON for any value
    that is not text."""
    params: dict[str, str] = {}
    for key, value in settings.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            params.update(flattened(value, f"{name}."))
        else:
            params[name] = value if isinstance(value, str) else json.dumps(value)
    return params

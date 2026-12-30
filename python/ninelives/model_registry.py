"""The exported policies in the local MLflow Model Registry, and which one is champion
(SPEC §9.13). Each version has its own copy of the policy in `<store>/models/<policy_hash>/`,
which a later export or resume never overwrites, so its hash tag stays true.
"""

import json
import logging
from pathlib import Path

from mlflow import MlflowClient
from mlflow.entities.model_registry import ModelVersion
from mlflow.exceptions import MlflowException

from ninelives.onnx_policy import policy_metadata, write_onnx

log = logging.getLogger(__name__)

MODEL_NAME = "ninelives-policy"
CHAMPION_ALIAS = "champion"
# Version tag, "true" or "false": whether the policy trained on shared play moments. A
# version without it has no known answer: it was registered before runs recorded this, or
# its run warm-started from a checkpoint outside a run folder.
PLAY_TAG = "trained_on_play_moments"


def register_policy(
    client: MlflowClient,
    store: Path,
    policy_json: str,
    run_id: str | None,
    trained_on_play_moments: bool | None = None,
) -> ModelVersion:
    """Registers the policy file text `policy_json`, tagged with its provenance and linked
    to the MLflow run `run_id` if there is one. A policy that is already registered keeps
    its version. `trained_on_play_moments` (None: not known) sets `PLAY_TAG`, which never
    goes back from "true"."""
    tags = policy_metadata(json.loads(policy_json), policy_json)
    existing = find_version(client, tags["policy_hash"])
    if existing is not None:
        log.info(f"{MODEL_NAME} version {existing.version} already holds this policy")
        if trained_on_play_moments is not None and existing.tags.get(PLAY_TAG) != "true":
            value = str(trained_on_play_moments).lower()
            client.set_model_version_tag(MODEL_NAME, existing.version, PLAY_TAG, value)
            return client.get_model_version(MODEL_NAME, existing.version)
        return existing
    folder = store / "models" / tags["policy_hash"]
    write_onnx(policy_json, folder / "policy.onnx")
    (folder / "policy.json").write_text(policy_json)
    if trained_on_play_moments is not None:
        tags[PLAY_TAG] = str(trained_on_play_moments).lower()
    create_model(client)
    version = client.create_model_version(MODEL_NAME, folder.as_uri(), run_id=run_id, tags=tags)
    log.info(f"registered {MODEL_NAME} version {version.version}")
    return version


def create_model(client: MlflowClient) -> None:
    """Creates the registered model the versions belong to, unless it is there already."""
    try:
        client.create_registered_model(MODEL_NAME)
    except MlflowException as error:
        if error.error_code != "RESOURCE_ALREADY_EXISTS":
            raise


def find_version(client: MlflowClient, policy_hash: str) -> ModelVersion | None:
    """The version holding the policy with this hash (hex digits), or None."""
    found = client.search_model_versions(
        f"name='{MODEL_NAME}' and tags.policy_hash='{policy_hash}'"
    )
    return found[0] if found else None


def champion_version(client: MlflowClient) -> ModelVersion | None:
    """The champion, or None before the first promotion. The model must be registered."""
    number = client.get_registered_model(MODEL_NAME).aliases.get(CHAMPION_ALIAS)
    return None if number is None else client.get_model_version(MODEL_NAME, number)


def set_champion(client: MlflowClient, version: ModelVersion) -> None:
    """Moves the champion alias to `version`."""
    client.set_registered_model_alias(MODEL_NAME, CHAMPION_ALIAS, version.version)

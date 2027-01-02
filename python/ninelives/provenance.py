"""Fingerprints that tie a result to the settings and policy it came from (plan G1).

The hashes are computed in Rust (`nl_rules::provenance`), the same code the Rust eval runner
uses, so one config gives one value in both. Kept apart from `export` so the eval command
does not need torch to start.
"""

import json
import re
import subprocess
from pathlib import Path

from ninelives.sim_config import CONFIGS_DIR, REPO_ROOT
from ninelives_sim import physics_hash, text_hash


def git_sha() -> str:
    """The commit a result was made from, with "-dirty" if configs or code differ from it
    (then the commit alone cannot reproduce the run); "unknown" outside a checkout."""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True
        )
        changed = subprocess.run(
            ["git", "status", "--porcelain", "--", "assets", "configs", "cpp", "crates", "python"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
    except OSError:
        return "unknown"
    sha = head.stdout.strip() or "unknown"
    return f"{sha}-dirty" if changed.stdout.strip() else sha


def contains_commit(git_sha: str, ancestor: str, repo: Path = REPO_ROOT) -> bool | None:
    """Whether the commit `git_sha` is `ancestor` or is built on it; None if this checkout
    cannot tell. A "-dirty" commit counts as its commit."""
    commit = git_sha.removesuffix("-dirty")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        return None
    try:
        found = subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, commit], cwd=repo, capture_output=True
        )
    except FileNotFoundError:  # no git on this machine
        return None
    # 0: an ancestor. 1: not one. Anything else: git does not know a commit.
    return {0: True, 1: False}.get(found.returncode)


def provenance(sim_config_json: str, policy_json: str | None) -> dict[str, str | None]:
    """The fields every eval artifact carries: `physics_hash` (vehicle, modes, pieces and
    approach settings), `controller_config_hash` (controllers.toml), `policy_hash` (the
    exported policy text; None when the controller loads none) and `git_sha`.
    `sim_config_json` is the text `load_sim_config` built, so the hashes cover what ran."""
    config = json.loads(sim_config_json)
    approach_toml = (CONFIGS_DIR / "approach.toml").read_text()
    return {
        "physics_hash": physics_hash(
            config["vehicle_toml"], config["modes_toml"], config["pieces_json"], approach_toml
        ),
        "controller_config_hash": text_hash([config["controllers_toml"]]),
        "policy_hash": None if policy_json is None else text_hash([policy_json]),
        "git_sha": git_sha(),
    }

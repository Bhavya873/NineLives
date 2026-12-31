"""CI and the Docker images build with the Rust version rust-toolchain.toml pins, and the game's
image with the wasm-bindgen of Cargo.lock.
"""

import re
import tomllib
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
RUST_IMAGE = re.compile(r"^FROM\s+(?:--\S+\s+)*rust(?::(\S+))?(?=\s|$)", re.MULTILINE)


def pinned_version() -> str:
    toolchain = tomllib.loads((REPO / "rust-toolchain.toml").read_text())
    return toolchain["toolchain"]["channel"]


def workflow_versions() -> list[tuple[str, str | None]]:
    """(file, version) for every step that installs Rust, in a workflow or an action of this
    repository; None if it names no version."""
    github = REPO / ".github"
    versions = []
    for path in sorted([*github.glob("workflows/*.yml"), *github.glob("actions/*/action.yml")]):
        content = yaml.safe_load(path.read_text())
        for job in content.get("jobs", {"action": content.get("runs")}).values():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("dtolnay/rust-toolchain@"):
                    version = step.get("with", {}).get("toolchain")
                    versions.append((str(path.relative_to(github)), version))
    return versions


def image_versions() -> list[tuple[str, str | None]]:
    """(file, version) for every Rust base image; the tag's `-bookworm` part is dropped."""
    versions = []
    for path in [REPO / "Dockerfile", *sorted((REPO / "deploy").glob("*Dockerfile"))]:
        for tag in RUST_IMAGE.findall(path.read_text()):
            versions.append((path.name, tag.split("-")[0] or None))
    return versions


def test_the_pin_is_an_exact_version():
    assert re.fullmatch(r"\d+\.\d+\.\d+", pinned_version()), (
        f'rust-toolchain.toml has channel "{pinned_version()}"; pin an exact x.y.z'
    )


def test_ci_and_docker_use_the_pinned_version():
    pinned = pinned_version()
    in_workflows, in_images = workflow_versions(), image_versions()
    assert in_workflows, "no workflow or action installs Rust; this check has nothing to read"
    assert in_images, "no Dockerfile has a Rust base image; this check has nothing to read"
    different = [
        f"{file} uses {version}" for file, version in in_workflows + in_images if version != pinned
    ]
    assert not different, f"rust-toolchain.toml pins {pinned}, but: {'; '.join(different)}"


def test_the_image_fetches_the_wasm_bindgen_of_the_lock_file():
    lock = tomllib.loads((REPO / "Cargo.lock").read_text())
    (locked,) = [package for package in lock["package"] if package["name"] == "wasm-bindgen"]
    dockerfile = (REPO / "Dockerfile").read_text()
    versions = re.findall(r"^ARG WASM_BINDGEN_VERSION=(\S+)$", dockerfile, re.MULTILINE)

    assert versions == [locked["version"]], (
        "set WASM_BINDGEN_VERSION in the Dockerfile to Cargo.lock's version, with its checksums"
    )

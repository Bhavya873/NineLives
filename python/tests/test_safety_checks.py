"""The type check, the secret scan and the holes check of scripts/check.sh with the real tools,
each in a small repository of its own. The tools are fetched into ~/.cache/ninelives-tools:
without a network these tests skip here, and fail on GitHub.
"""

import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pytest
from check_sandbox import REPO, Repository

ON_GITHUB = os.environ.get("GITHUB_ACTIONS", "")


def real_repository(folder: Path) -> Repository:
    repository = Repository(folder)
    repository.env.update(NINELIVES_VENV=sys.prefix, GITHUB_ACTIONS=ON_GITHUB)
    return repository


def run_step(repository: Repository, step: str, **env: str) -> subprocess.CompletedProcess[str]:
    done = repository.check("--step", step, **env)
    if "NOT RUN" in done.stdout:
        pytest.skip(done.stdout.strip())
    return done


def passes(done: subprocess.CompletedProcess[str]) -> None:
    assert done.returncode == 0, done.stdout + done.stderr


# ---- Secrets -----------------------------------------------------------------------------


def fake_key() -> str:
    """A token of GitHub's shape, joined here so that no file holds it whole."""
    alphabet = string.ascii_letters + string.digits
    return "ghp" + "_" + "".join(secrets.choice(alphabet) for _ in range(36))


@pytest.fixture
def project(tmp_path: Path) -> Repository:
    repository = real_repository(tmp_path)
    repository.write("app.py", "name = 'nine'\n")
    repository.start()
    return repository


def leave_key(project: Repository, key: str, where: str) -> None:
    line = f"token = '{key}'\n"
    if where == "untracked":
        project.write("new file.py", line)
        return
    project.write("app.py", line)
    if where in ("committed", "committed and removed"):
        project.commit("add")
    if where == "committed and removed":
        project.write("app.py", "")
        project.commit("remove")
    if where in ("staged", "staged and removed"):
        project.git("add", "app.py")
    if where == "staged and removed":
        project.write("app.py", "")


@pytest.mark.parametrize(
    "where",
    [
        "committed",
        "committed and removed",
        "staged",
        "staged and removed",
        "unstaged",
        "untracked",
    ],
)
def test_a_key_fails_the_scan_and_is_not_shown(project: Repository, where: str) -> None:
    key = fake_key()
    leave_key(project, key, where)

    done = run_step(project, "secrets")

    assert done.returncode == 1, done.stdout + done.stderr
    assert "github-pat" in done.stdout
    assert "REDACTED" in done.stdout
    assert key[4:] not in done.stdout + done.stderr


def test_a_key_added_while_merging_is_seen(project: Repository) -> None:
    project.git("checkout", "-q", "-b", "side")
    project.write("side.py", "")
    project.commit("side")
    project.git("checkout", "-q", "work")
    project.write("work.py", "")
    project.commit("work")
    project.git("merge", "-q", "--no-commit", "side")
    project.write("app.py", f"token = '{fake_key()}'\n")
    project.commit("merge")

    done = run_step(project, "secrets")

    assert done.returncode == 1, done.stdout + done.stderr


def test_a_clean_change_passes(project: Repository) -> None:
    project.write("app.py", "name = 'lives'\n")
    project.commit("rename")
    project.write("new.py", "count = 9\n")

    passes(run_step(project, "secrets"))


@pytest.mark.parametrize("obstacle", ["unreadable file", "unreadable folder", "empty repository"])
def test_uncommitted_files_that_cannot_be_read_fail_the_scan(
    project: Repository, obstacle: str
) -> None:
    project.write("new.py", f"token = '{fake_key()}'\n")
    locked = None
    if obstacle == "empty repository":
        project.git("init", "-q", "nested")
    else:
        project.write("locked/notes.txt", "")
        locked = project.root / "locked"
        if obstacle == "unreadable file":
            locked = locked / "notes.txt"
        locked.chmod(0)

    try:
        done = run_step(project, "secrets")
    finally:
        if locked:
            locked.chmod(0o700)

    assert done.returncode != 0, done.stdout + done.stderr
    assert "not scanned" in done.stderr


def test_a_full_run_shows_no_key_in_its_output_or_logs(project: Repository) -> None:
    key = fake_key()
    project.write("docs/notes.md", f"token = '{key}'\n")

    done = project.check()

    if "NOT RUN" in done.stdout:
        pytest.skip(done.stdout.strip())
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAILED secrets" in done.stdout
    logs = "".join(log.read_text() for log in (project.root / "build/check").glob("*.log"))
    assert logs
    assert key[4:] not in done.stdout + done.stderr + logs


# ---- Types -------------------------------------------------------------------------------


def test_only_a_new_type_error_fails_and_no_run_rewrites_the_baseline(tmp_path: Path) -> None:
    project = real_repository(tmp_path)
    project.write("python/pyproject.toml", (REPO / "python" / "pyproject.toml").read_text())
    project.write("python/ninelives/__init__.py", "")
    shutil.copytree(REPO / "python" / "typings", project.root / "python" / "typings")
    project.write("python/ninelives/old.py", 'count: int = "nine"\n')
    project.start()
    first = run_step(project, "python-types")
    assert first.returncode == 1, first.stdout + first.stderr
    write_baseline(project)
    baseline = project.root / "python/.basedpyright/baseline.json"
    written = baseline.read_bytes()

    passes(run_step(project, "python-types"))
    # The same rule at the same column as the old error, one line further down.
    project.write("python/ninelives/old.py", 'count: int = "nine"\nlives: int = "nine"\n')
    added = run_step(project, "python-types")
    project.write("python/ninelives/old.py", "count: int = 9\n")
    fixed = run_step(project, "python-types")

    assert added.returncode == 1, added.stdout + added.stderr
    assert "1 error," in added.stdout
    passes(fixed)
    assert baseline.read_bytes() == written


def write_baseline(project: Repository) -> None:
    """As CONTRIBUTING.md says to update it."""
    node, basedpyright = (
        project.check("--tool-folder", tool).stdout.strip() for tool in ("node", "basedpyright")
    )
    subprocess.run(
        [
            f"{node}/nodejs_wheel/bin/node",
            f"{basedpyright}/basedpyright/index.js",
            "--project",
            "python",
            "--pythonpath",
            sys.executable,
            "--writebaseline",
        ],
        cwd=project.root,
        env=project.env,
        check=False,
        capture_output=True,
    )


# ---- Holes -------------------------------------------------------------------------------

# A name nobody has published, so that only the package with the hole is ever reported.
UNPUBLISHED = "ninelives-test-unpublished"
CARGO_LOCK = f"""version = 4

[[package]]
name = "{UNPUBLISHED}"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
"""
NPM_LOCK = f"""{{
  "name": "web", "lockfileVersion": 3,
  "packages": {{ "node_modules/{UNPUBLISHED}": {{ "version": "1.0.0" }} }}
}}
"""


@pytest.fixture
def locked(tmp_path: Path) -> Repository:
    try:
        urllib.request.urlopen("https://api.osv.dev/v1/vulns/GHSA-462w-v97r-4m45", timeout=20)
    except (urllib.error.URLError, TimeoutError) as error:
        if ON_GITHUB:
            raise
        pytest.skip(f"osv.dev does not answer: {error}")
    repository = real_repository(tmp_path)
    repository.write("Cargo.lock", CARGO_LOCK)
    repository.write("web/package-lock.json", NPM_LOCK)
    repository.write("python/requirements-dev.lock", "jinja2==2.4.1\n")
    repository.write("osv-scanner.toml", "")
    repository.start()
    return repository


def ignore(project: Repository, holes: list[str], until: date) -> None:
    project.write(
        "osv-scanner.toml",
        "".join(
            f'[[IgnoredVulns]]\nid = "{hole}"\neffectiveUntil = {until}\nreason = "test"\n'
            for hole in holes
        ),
    )


def test_a_hole_fails_until_ignored_and_again_after_the_end_date(locked: Repository) -> None:
    found = run_step(locked, "holes")
    holes = sorted(set(re.findall(r"https://osv\.dev/([\w-]+)", found.stdout)))
    assert found.returncode == 1, found.stdout + found.stderr
    assert holes

    ignore(locked, holes, date.today() + timedelta(days=20))
    passes(run_step(locked, "holes"))
    ignore(locked, holes, date.today() - timedelta(days=1))
    assert run_step(locked, "holes").returncode == 1


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("web/package-lock.json", '{"lockfileVersion": 3, "packages": {'),
        ("Cargo.lock", "[[package]\n"),
        ("python/requirements-dev.lock", "@@@ not = = a lock\n"),
    ],
)
def test_a_broken_lock_file_fails(locked: Repository, path: str, text: str) -> None:
    locked.write("python/requirements-dev.lock", f"{UNPUBLISHED}==1.0.0\n")
    passes(run_step(locked, "holes"))
    locked.write(path, text)

    assert run_step(locked, "holes").returncode != 0


def test_a_scanner_that_cannot_reach_osv_fails(locked: Repository) -> None:
    locked.write("python/requirements-dev.lock", f"{UNPUBLISHED}==1.0.0\n")
    passes(run_step(locked, "holes"))

    done = run_step(locked, "holes", HTTPS_PROXY="http://127.0.0.1:9")

    assert done.returncode != 0, done.stdout


def test_every_committed_ignore_has_a_reason_and_ends_within_30_days() -> None:
    config = tomllib.loads((REPO / "osv-scanner.toml").read_text())

    # Nothing else, such as a whole package left out, gets round the end date.
    assert set(config) <= {"IgnoredVulns"}
    for entry in config.get("IgnoredVulns", []):
        assert set(entry) == {"id", "effectiveUntil", "reason"}, entry
        assert entry["reason"].strip(), entry
        assert entry["effectiveUntil"] <= date.today() + timedelta(days=30), entry

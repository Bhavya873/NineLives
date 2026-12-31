"""scripts/check.sh and .github/workflows/ci.yml: which changes run which checks, what a local
run reports, and that CI keeps no check command of its own. The script runs in a small
repository of its own, with stand-ins for cargo, cmake, npm, docker, gh and the venv.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "check.sh"
WORKFLOW = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
JOBS = ["rust", "python", "web", "mujoco", "docker"]
EVERYTHING = ("rust python web cpp", "rust python web mujoco docker")

# What running each step's command by hand would look like in a workflow.
SIGNATURES = {
    "rust-format": ["cargo fmt"],
    "rust-clippy": ["cargo clippy"],
    "rust-test": ["cargo test"],
    "rust-speed-sweep": ["speed_sweep"],
    "python-module": ["maturin develop", "maturin build"],
    "python-ruff": ["ruff check", "ruff format"],
    "python-pytest": ["pytest"],
    "mujoco-pytest": ["pytest"],
    "flight-check": ["ninelives.flight_check"],
    "cpp-build": ["cmake -S", "cmake --build"],
    "cpp-test": ["ctest"],
    "cpp-sanitize": ["NINELIVES_SANITIZE"],
    "cpp-tsan": ["NINELIVES_TSAN"],
    "cpp-linux": ["linux.Dockerfile"],
    "web-lint": ["npm run lint", "eslint", "prettier"],
    "web-wasm": ["npm run wasm"],
    "web-test-wasm": ["test:wasm", "node --test"],
    "web-build": ["npm run build"],
    "web-e2e": ["test:e2e", "playwright test"],
    "web-wasm-size": ["wasm:release", "npm run size"],
}
LOCAL_ONLY_STEPS = {"cpp-linux"}
JOB_STEPS = {
    "changes": set(),
    "rust": {"rust-format", "rust-clippy", "rust-test", "rust-speed-sweep"},
    "python": {"python-module", "python-ruff", "python-pytest"},
    "mujoco": {
        "python-module",
        "cpp-build",
        "cpp-test",
        "cpp-sanitize",
        "cpp-tsan",
        "mujoco-pytest",
        "flight-check",
    },
    "web": {"web-lint", "web-wasm", "web-test-wasm", "web-build", "web-e2e", "web-wasm-size"},
    "docker": set(),
}

# One stand-in for every tool: it logs the call, and fails with a long log if asked to.
STUB = """#!/usr/bin/env bash
name=$(basename "$0")
echo "$name $*" >>"$STUB_CALLS"
case "$name $*" in
  "node --version") echo "${STUB_NODE:-v22.18.0}"; exit 0 ;;
  "gh run list"*) printf '%s\\n' ${STUB_GREEN:-}; exit "${STUB_GH_STATUS:-0}" ;;
  "docker info")
    if [ -n "${STUB_DOCKER_HANGS:-}" ]; then exec sleep 60; fi
    exit "${STUB_DOCKER_STATUS:-0}" ;;
esac
if [ -n "${STUB_FAIL:-}" ] && grep -qE -- "$STUB_FAIL" <<<"$name $*"; then
  for line in $(seq 1 400); do echo "error line $line of $name, padded to be long enough"; done
  echo "last line of $name $1"
  exit 1
fi
"""
TOOLS = ["cargo", "cmake", "ctest", "node", "npm", "docker", "gh", "python3"]
VENV_TOOLS = ["python", "maturin", "pip", "ruff", "pytest"]


class Sandbox:
    """A git repository holding the script, with `nightly` at its first commit."""

    def __init__(self, folder: Path) -> None:
        self.root = folder / "repo"
        self.calls = folder / "calls"
        tools = folder / "tools"
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("GITHUB_", "NINELIVES_", "STUB_", "GIT_"))
        }
        self.env.update(
            PATH=f"{tools}{os.pathsep}{os.environ['PATH']}",
            STUB_CALLS=str(self.calls),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_AUTHOR_NAME="test",
            GIT_AUTHOR_EMAIL="test@example.invalid",
            GIT_COMMITTER_NAME="test",
            GIT_COMMITTER_EMAIL="test@example.invalid",
        )
        for tool_folder, names in ((tools, TOOLS), (self.root / ".venv" / "bin", VENV_TOOLS)):
            tool_folder.mkdir(parents=True)
            for name in names:
                (tool_folder / name).write_text(STUB)
                (tool_folder / name).chmod(0o755)
        (self.root / "scripts").mkdir()
        shutil.copy(SCRIPT, self.root / "scripts" / "check.sh")
        self.write(".gitignore", ".venv/\nbuild/\nweb/node_modules/\n")
        self.write("web/package-lock.json", "{}")
        self.write("web/node_modules/.package-lock.json", "{}")
        self.write("python/module.py", "value = 1\n")
        self.git("init", "-q", "-b", "work")
        self.commit("start")
        self.git("branch", "nightly")

    def write(self, path: str, text: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def git(self, *arguments: str) -> str:
        done = subprocess.run(
            ["git", *arguments],
            cwd=self.root,
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        )
        return done.stdout.strip()

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def check(self, *arguments: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "scripts/check.sh", *arguments],
            cwd=self.root,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=120,
        )

    def github_jobs(self, **env: str) -> dict[str, str]:
        output = self.root.parent / "github_output"
        output.write_text("")
        done = self.check("--github-jobs", GITHUB_OUTPUT=str(output), **env)
        assert done.returncode == 0, done.stdout + done.stderr
        return dict(line.split("=") for line in output.read_text().splitlines())

    def called(self) -> str:
        return self.calls.read_text() if self.calls.exists() else ""


@pytest.fixture
def sandbox(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def affected(*paths: str) -> tuple[str, str]:
    done = subprocess.run(
        ["bash", str(SCRIPT), "--affected", *paths], capture_output=True, text=True, check=True
    )
    parts, jobs = done.stdout.splitlines()
    return parts.removeprefix("parts:").strip(), jobs.removeprefix("jobs:").strip()


@pytest.mark.parametrize(
    ("path", "parts", "jobs"),
    [
        ("crates/nl-sim/src/lib.rs", "rust python web", "rust python web mujoco docker"),
        ("configs/vehicle.toml", "rust python web cpp", "rust python web mujoco docker"),
        ("courses/arena.json", "rust python web", "rust python web mujoco docker"),
        ("models/policy.json", "rust python web", "rust python web mujoco docker"),
        ("python/ninelives/env.py", "python", "python mujoco"),
        ("sql/peaks.sql", "python", "python mujoco"),
        ("web/src/game/main.ts", "web", "web docker"),
        ("web/public/runs/index.json", "python web", "python web mujoco docker"),
        ("web/public/checkpoints/a.json", "python web", "python web mujoco docker"),
        ("web/bench/car-scene.xml", "python web", "python web mujoco docker"),
        ("cpp/src/batch.cpp", "python cpp", "python mujoco"),
        ("cpp/tests/data/nlsim_actuators.csv", "rust python cpp", "rust python mujoco"),
        ("assets/car/car.urdf", "python cpp", "python mujoco"),
        ("results/eval_pd_A_realistic.json", "python web", "python web mujoco"),
        ("deploy/nginx.conf.template", "", "docker"),
        ("deploy/moments.Dockerfile", "python", "python mujoco docker"),
        ("docs/reported-car.md", "python", "python mujoco"),
        ("docs/plans/tracked-runs.md", "python", "python mujoco"),
        ("docs/training-setup.md", "python", "python mujoco"),
        ("docs/DECISIONS.md", "", ""),
        ("README.md", "", ""),
        ("SPEC.md", "", ""),
        ("CONTRIBUTING.md", "", ""),
        ("Cargo.lock", *EVERYTHING),
        ("a-new-folder/file", *EVERYTHING),
        (".github/workflows/ci.yml", *EVERYTHING),
        ("scripts/check.sh", *EVERYTHING),
    ],
)
def test_a_changed_path_runs_the_parts_and_jobs_that_read_it(
    path: str, parts: str, jobs: str
) -> None:
    assert affected(path) == (parts, jobs)


def test_every_doc_a_python_test_reads_runs_the_python_checks() -> None:
    """The table lists those docs by hand: any other file in docs/ runs nothing."""
    read_from_docs = re.compile(r"""/\s*"docs"((?:\s*/\s*"[^"]+")+)""")
    docs = {
        "/".join(["docs", *re.findall(r'"([^"]+)"', match)])
        for test in (REPO / "python" / "tests").glob("*.py")
        for match in read_from_docs.findall(test.read_text())
    }

    assert docs
    skipped = sorted(doc for doc in docs if "python" not in affected(doc)[0].split())
    assert skipped == []


def test_several_paths_run_each_part_once() -> None:
    assert affected("python/a.py", "web/a.ts", "python/b.py") == (
        "python web",
        "python web mujoco docker",
    )


@pytest.mark.parametrize(
    "folder", ["web/bench", "web/public/runs", "cpp/tests/data", "web", "cpp", "deploy"]
)
def test_a_folder_stands_for_every_file_in_it(folder: str) -> None:
    files = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", folder],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()

    assert affected(folder) == affected(f"{folder}/") == affected(*files)


def test_a_folder_reports_what_its_narrower_lines_add() -> None:
    assert affected("web/bench") == ("python web", "python web mujoco docker")
    assert affected("web") == ("python web", "python web mujoco docker")


def test_an_empty_folder_is_refused(sandbox: Sandbox) -> None:
    (sandbox.root / "empty").mkdir()

    done = sandbox.check("--affected", "empty")

    assert done.returncode == 2
    assert "no files in folder empty" in done.stderr


def test_an_uncommitted_change_runs_only_its_part(sandbox: Sandbox) -> None:
    sandbox.write("python/module.py", "value = 2\n")

    done = sandbox.check()

    assert done.returncode == 0, done.stdout + done.stderr
    assert "Parts: python" in done.stdout
    assert "pytest python/tests" in sandbox.called()
    assert "cargo" not in sandbox.called()


@pytest.mark.parametrize("change", ["committed", "untracked", "deleted", "moved"])
def test_every_kind_of_change_is_seen(sandbox: Sandbox, change: str) -> None:
    if change == "committed":
        sandbox.write("python/module.py", "value = 2\n")
        sandbox.commit("change")
    elif change == "untracked":
        sandbox.write("python/a name with spaces.py", "")
    elif change == "deleted":
        (sandbox.root / "python/module.py").unlink()
    else:
        (sandbox.root / "docs").mkdir()
        sandbox.git("mv", "python/module.py", "docs/module.md")

    done = sandbox.check()

    assert "Parts: python" in done.stdout, done.stdout + done.stderr


def test_nothing_changed_says_how_to_run_everything(sandbox: Sandbox) -> None:
    done = sandbox.check()

    assert done.returncode == 0
    assert "Use --all" in done.stdout
    assert sandbox.called() == ""


def test_without_a_nightly_branch_every_part_runs(sandbox: Sandbox) -> None:
    sandbox.git("branch", "-D", "nightly")

    done = sandbox.check()

    assert done.returncode == 0, done.stdout + done.stderr
    assert "Parts: rust python web cpp" in done.stdout


def test_all_runs_the_local_steps_and_lists_what_is_left_to_github(sandbox: Sandbox) -> None:
    done = sandbox.check("--all")

    assert done.returncode == 0, done.stdout + done.stderr
    called = sandbox.called()
    for command in ["cargo clippy", "cargo test", "pytest", "ctest", "npm run test:wasm"]:
        assert command in called
    for command in ["test:e2e", "wasm:release", "flight_check", "speed_sweep", "TSAN"]:
        assert command not in called
    assert "Left to GitHub: browser tests" in done.stdout


def test_failures_are_listed_with_how_to_repeat_them_within_the_limit(sandbox: Sandbox) -> None:
    done = sandbox.check("--all", STUB_FAIL="^(cargo|ruff|npm|ctest)")

    ending = done.stdout[done.stdout.index("FAILED ") :]
    assert done.returncode == 1
    assert len(ending) <= 6000
    for step in ["rust-format", "rust-clippy", "rust-test", "python-ruff", "web-lint"]:
        assert f"FAILED {step}\n  repeat: scripts/check.sh --step {step}\n" in ending
    assert (
        "FAILED cpp-test\n  repeat: scripts/check.sh --step cpp-build"
        " && scripts/check.sh --step cpp-test\n"
    ) in ending
    assert "last line of cargo test" in ending
    assert "Left to GitHub" in ending


def test_a_step_that_needs_a_failed_build_is_reported_as_not_run(sandbox: Sandbox) -> None:
    done = sandbox.check("--all", STUB_FAIL="^cmake -S cpp -B .*/build/cpp ")

    assert done.returncode == 1
    assert "cpp-test (needs cpp-build)" in done.stdout
    assert "mujoco-pytest (needs cpp-build)" in done.stdout
    assert not re.search(r"ctest --test-dir \S*/build/cpp ", sandbox.called())


def test_without_docker_the_linux_check_is_not_run_and_nothing_fails(sandbox: Sandbox) -> None:
    done = sandbox.check("--all", STUB_DOCKER_STATUS="1")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "NOT RUN cpp-linux" in done.stdout
    assert "colima start" in done.stdout
    assert "docker build" not in sandbox.called()


def test_a_docker_daemon_that_hangs_counts_as_not_answering(sandbox: Sandbox) -> None:
    done = sandbox.check("--step", "cpp-linux", STUB_DOCKER_HANGS="1", NINELIVES_DOCKER_WAIT_S="1")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "NOT RUN cpp-linux" in done.stdout
    assert "docker build" not in sandbox.called()


def test_the_build_folder_can_be_moved_out_of_the_repository(sandbox: Sandbox) -> None:
    build = sandbox.root.parent / "elsewhere"

    done = sandbox.check("--step", "cpp-build", NINELIVES_BUILD_DIR=str(build))

    assert done.returncode == 0, done.stdout + done.stderr
    assert f"cmake --build {build}/cpp " in sandbox.called()
    assert not (sandbox.root / "build").exists()


@pytest.mark.parametrize(
    ("arguments", "env", "message"),
    [
        (["--step", "no-such-step"], {}, "unknown step 'no-such-step'"),
        (["--step", "web-lint"], {"STUB_NODE": "v22.17.1"}, "needs 22.18 or newer"),
        (["--step", "python-ruff"], {"NINELIVES_VENV": "missing"}, "no Python venv"),
        (["--affected"], {}, "at least one path"),
    ],
)
def test_a_wrong_setup_or_argument_says_what_to_fix(
    sandbox: Sandbox, arguments: list[str], env: dict[str, str], message: str
) -> None:
    done = sandbox.check(*arguments, **env)

    assert done.returncode == 2
    assert message in done.stderr


def test_stale_node_modules_name_npm_ci(sandbox: Sandbox) -> None:
    os.utime(sandbox.root / "web/node_modules/.package-lock.json", (0, 0))

    done = sandbox.check("--step", "web-lint")

    assert done.returncode == 2
    assert "npm ci" in done.stderr


def all_jobs(answer: str) -> dict[str, str]:
    return dict.fromkeys(JOBS, answer)


def test_nightly_compares_with_its_last_green_commit(sandbox: Sandbox) -> None:
    green = sandbox.git("rev-parse", "HEAD")
    sandbox.write("web/src/a.ts", "")
    sandbox.commit("web only")

    jobs = sandbox.github_jobs(
        GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/nightly", STUB_GREEN=green
    )

    assert jobs == {**all_jobs("false"), "web": "true", "docker": "true"}


@pytest.mark.parametrize("case", ["no green run", "gh fails", "green commit not an ancestor"])
def test_nightly_without_a_usable_green_commit_runs_every_job(sandbox: Sandbox, case: str) -> None:
    env = {"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/nightly"}
    if case == "gh fails":
        env["STUB_GH_STATUS"] = "1"
    if case == "green commit not an ancestor":
        sandbox.git("checkout", "-q", "-b", "other")
        env["STUB_GREEN"] = sandbox.commit("elsewhere")
        sandbox.git("checkout", "-q", "work")

    assert sandbox.github_jobs(**env) == all_jobs("true")


def test_main_runs_every_job(sandbox: Sandbox) -> None:
    green = sandbox.git("rev-parse", "HEAD")

    jobs = sandbox.github_jobs(
        GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main", STUB_GREEN=green
    )

    assert jobs == all_jobs("true")


def test_a_pull_request_compares_with_its_merge_base(sandbox: Sandbox) -> None:
    sandbox.git("update-ref", "refs/remotes/origin/main", "HEAD")
    sandbox.write("python/module.py", "value = 2\n")
    sandbox.commit("python only")

    jobs = sandbox.github_jobs(GITHUB_EVENT_NAME="pull_request", GITHUB_BASE_REF="main")

    assert jobs == {**all_jobs("false"), "python": "true", "mujoco": "true"}


def run_commands(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job["steps"])


def own_commands(job: dict) -> str:
    """The job's commands without its calls of the script, whose step names hold some."""
    return re.sub(r"scripts/check\.sh --step [\w-]+", "", run_commands(job))


def test_the_workflow_writes_no_check_command_of_its_own() -> None:
    steps = subprocess.run(
        ["bash", str(SCRIPT), "--steps"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert sorted(steps) == sorted(SIGNATURES), "give every step of check.sh a signature"
    written = [
        f"job {name} runs `{signature}` itself"
        for name, job in WORKFLOW["jobs"].items()
        if name != "docker"
        for signature in sorted({text for texts in SIGNATURES.values() for text in texts})
        if signature in own_commands(job)
    ]
    assert not written, "; ".join(written)


def test_each_job_calls_its_steps() -> None:
    called = {
        name: set(re.findall(r"scripts/check\.sh --step ([\w-]+)", run_commands(job)))
        for name, job in WORKFLOW["jobs"].items()
    }

    assert {name: called[name] for name in JOB_STEPS} == JOB_STEPS
    assert set().union(*called.values()) == set(SIGNATURES) - LOCAL_ONLY_STEPS


def test_the_workflow_keeps_its_job_names_and_has_no_paths_filter() -> None:
    triggers = WORKFLOW[True]  # YAML reads the key `on` as true.

    assert set(JOBS) <= set(WORKFLOW["jobs"])
    for trigger in triggers.values():
        assert not {"paths", "paths-ignore"} & set(trigger or {})


def test_the_first_job_reads_the_table_with_the_whole_history() -> None:
    changes = WORKFLOW["jobs"]["changes"]
    checkout, choose = changes["steps"]

    assert checkout["with"]["fetch-depth"] == 0
    assert choose["run"] == "scripts/check.sh --github-jobs"
    assert changes["outputs"] == {job: f"${{{{ steps.jobs.outputs.{job} }}}}" for job in JOBS}


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize(
    ("result", "answer", "runs"),
    [
        ("success", "true", True),
        ("success", "false", False),
        ("success", "", True),
        ("failure", "", True),
        ("failure", "false", True),
    ],
)
def test_a_job_skips_only_on_an_exact_false_from_a_first_job_that_passed(
    job: str, result: str, answer: str, runs: bool
) -> None:
    workflow_job = WORKFLOW["jobs"][job]
    condition = workflow_job["if"].removeprefix("${{").removesuffix("}}").strip()
    expression = (
        condition.replace("!cancelled()", "True")
        .replace("needs.changes.result", repr(result))
        .replace(f"needs.changes.outputs.{job}", repr(answer))
        .replace("&&", "and")
        .replace("||", "or")
    )

    assert condition.startswith("!cancelled() && (")
    assert workflow_job["needs"] == "changes"
    assert eval(expression) is runs


def test_the_linux_image_installs_the_locked_versions() -> None:
    image = (REPO / "cpp" / "linux.Dockerfile").read_text()
    lock = (REPO / "python" / "requirements-dev.lock").read_text()
    pins = re.findall(r"\b(mujoco|numpy|pybind11)==([\d.]+)", image)

    assert sorted(name for name, _ in pins) == ["mujoco", "numpy", "pybind11"]
    for name, version in pins:
        assert f"\n{name}=={version}\n" in lock


def test_the_linux_image_runs_the_scripts_cpp_steps_and_writes_no_command_of_its_own() -> None:
    image = (REPO / "cpp" / "linux.Dockerfile").read_text()
    command = image[image.index("\nCMD ") :]

    assert "for step in cpp-build cpp-test cpp-sanitize; do /repo/scripts/check.sh" in command
    assert not [text for texts in SIGNATURES.values() for text in texts if text in command]

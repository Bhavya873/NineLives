"""scripts/check.sh and .github/workflows: which changes run which checks, what a local run
reports, that CI keeps no check command of its own, and that its split jobs drop nothing. The
script runs in a small repository of its own, with stand-ins for cargo, cmake, npm, docker, gh
and the venv.
"""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import pytest
import yaml
from check_sandbox import PINNED_TOOLS, REPO, SCRIPT, Sandbox
from shards import SECONDS, TESTS_DIR, deal, seconds

WORKFLOW = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
DAILY = yaml.safe_load((REPO / ".github" / "workflows" / "daily.yml").read_text())
IMAGES = yaml.safe_load((REPO / ".github" / "workflows" / "docker.yml").read_text())
MODULE_KEYS = yaml.safe_load(
    (REPO / ".github" / "actions" / "module-cache-keys" / "action.yml").read_text()
)
JOBS = ["rust", "python", "web", "mujoco", "docker"]
EVERYTHING = ("rust python web cpp", "rust python web mujoco docker")

# What running each step's command by hand would look like in a workflow.
SIGNATURES = {
    "secrets": ["gitleaks"],
    "rust-format": ["cargo fmt"],
    "rust-clippy": ["cargo clippy"],
    "rust-no-rapier": ["cargo tree"],
    "rust-test": ["cargo test"],
    "rust-test-control": ["cargo test"],
    "rust-test-rest": ["cargo test"],
    "rust-speed-sweep": ["speed_sweep"],
    "python-module": ["maturin develop", "maturin build"],
    "python-ruff": ["ruff check", "ruff format"],
    "python-types": ["basedpyright"],
    "python-pytest": ["pytest"],
    "holes": ["osv-scanner"],
    "cpp-memory": ["NINELIVES_TEST_SEED"],
    "mujoco-pytest": ["pytest"],
    "flight-check": ["ninelives.flight_check"],
    "cpp-build": ["cmake -S", "cmake --build"],
    "cpp-test": ["ctest"],
    "cpp-sanitize": ["NINELIVES_SANITIZE"],
    "cpp-tsan": ["NINELIVES_TSAN"],
    "cpp-linux": ["linux.Dockerfile"],
    "web-lint": ["npm run lint", "eslint", "prettier"],
    "web-wasm": ["npm run wasm"],
    "web-wasm-e2e": ["npm run wasm:e2e"],
    "web-test-wasm": ["test:wasm", "node --test"],
    "web-build": ["npm run build"],
    "web-e2e": ["test:e2e", "playwright test", "e2e-shard"],
    "web-wasm-size": ["wasm:release", "npm run size"],
    "web-install": ["npm ci"],
    "web-types": ["tsc -p"],
    "device-rust-test": ["cargo test"],
    "device-pytest": ["pytest"],
}
# GitHub runs rust-test in its two halves, and the tests of python-pytest in mujoco-pytest.
# The last four are how --device runs on one machine what the jobs of ci.yml do whole.
LOCAL_ONLY_STEPS = {
    "cpp-linux",
    "rust-test",
    "python-pytest",
    "web-install",
    "web-types",
    "device-rust-test",
    "device-pytest",
}
DAILY_STEPS = {"holes", "cpp-memory"}
# The jobs of each group, which its gathering job (the key) waits for.
GROUPS = {
    "rust": ["rust-checks", "rust-control"],
    "python": ["python-checks", "pytest"],
    "mujoco": [
        "cpp-test",
        "cpp-sanitize",
        "cpp-tsan",
        "pytest",
        "install-linux",
        "install-macos",
    ],
    "web": ["web-checks", "web-e2e", "web-size"],
    "docker": ["docker-images"],
}
JOB_STEPS = {
    "changes": set(),
    "secrets": {"secrets"},
    "rust-checks": {
        "rust-format",
        "rust-clippy",
        "rust-no-rapier",
        "rust-test-rest",
        "rust-speed-sweep",
    },
    "rust-control": {"rust-test-control"},
    "python-checks": {"python-ruff", "python-types"},
    "pytest": {"python-module", "cpp-build", "mujoco-pytest"},
    "cpp-test": {"python-module", "cpp-build", "cpp-test", "flight-check"},
    "cpp-sanitize": {"cpp-sanitize"},
    "cpp-tsan": {"cpp-tsan"},
    "web-checks": {"web-lint", "web-wasm", "web-test-wasm", "web-build"},
    "web-e2e": {"web-wasm-e2e", "web-build", "web-e2e"},
    "web-size": {"web-wasm-size"},
    "docker-images": set(),
    # They run scripts/install.sh, not a step of check.sh (test_install_script.py).
    "install-linux": set(),
    "install-macos": set(),
    **{group: set() for group in GROUPS},
}
# The most jobs GitHub runs at once for this account.
JOBS_AT_ONCE = 20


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
        ("crates/nl-sim/src/lib.rs", "rust python web", "rust python web mujoco"),
        ("configs/vehicle.toml", "rust python web cpp", "rust python web mujoco"),
        ("courses/arena.json", "rust python web", "rust python web mujoco"),
        ("models/policy.json", "rust python web", "rust python web mujoco"),
        ("python/ninelives/env.py", "python", "python mujoco"),
        ("sql/peaks.sql", "python", "python mujoco"),
        ("crates/nl-sim/Cargo.toml", "rust python web", "rust python web mujoco docker"),
        ("web/src/game/main.ts", "web", "web"),
        ("web/tests/hud.spec.ts", "web", "web"),
        ("web/package-lock.json", "web", "web docker"),
        ("web/.npmrc", "web", "web docker"),
        ("web/vite.config.ts", "web", "web docker"),
        ("web/tsconfig.node.json", "web", "web docker"),
        ("web/scripts/build-wasm.mjs", "web", "web docker"),
        ("web/scripts/report-wasm-size.mjs", "web", "web docker"),
        ("web/public/runs/index.json", "python web", "python web mujoco"),
        ("web/public/checkpoints/a.json", "python web", "python web mujoco"),
        ("web/bench/car-scene.xml", "python web", "python web mujoco"),
        ("cpp/src/batch.cpp", "python cpp", "python mujoco"),
        ("cpp/tests/data/nlsim_actuators.csv", "rust python cpp", "rust python mujoco"),
        ("assets/car/car.urdf", "python web cpp", "python web mujoco"),
        ("results/eval_pd_A_realistic.json", "python web", "python web mujoco"),
        ("results/obstacle_hits_current.json", "rust python web", "rust python web mujoco"),
        ("deploy/nginx.conf.template", "", "docker"),
        ("deploy/moments.Dockerfile", "python", "python mujoco docker"),
        ("docs/reported-car.md", "python", "python mujoco"),
        ("docs/plans/tracked-runs.md", "python", "python mujoco"),
        ("docs/training-setup.md", "python", "python mujoco"),
        ("docs/ideas/an-idea.yaml", "python", "python mujoco"),
        ("docs/ideas.md", "", ""),
        ("docs/landing-examples.md", "python", "python mujoco"),
        ("docs/images/landing-examples/level_1_m_drop.png", "python", "python mujoco"),
        ("docs/control-link.md", "rust", "rust"),
        ("docs/DECISIONS.md", "", ""),
        ("README.md", "", ""),
        ("SPEC.md", "", ""),
        ("CONTRIBUTING.md", "", ""),
        ("Cargo.lock", *EVERYTHING),
        ("rust-toolchain.toml", *EVERYTHING),
        ("Dockerfile", *EVERYTHING),
        (".dockerignore", *EVERYTHING),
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
        "python web mujoco",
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
    assert affected("web/bench") == ("python web", "python web mujoco")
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
    assert [line.split()[0] for line in sandbox.called().splitlines()] == ["gitleaks"]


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


ENGINE_FREE_CRATES = ["nl-rules", "nl-control", "nl-policy"]


def test_every_engine_free_crate_has_its_dependencies_checked(sandbox: Sandbox) -> None:
    done = sandbox.check("--step", "rust-no-rapier")

    assert done.returncode == 0, done.stdout + done.stderr
    for crate in ENGINE_FREE_CRATES:
        assert f"cargo tree -p {crate} -e normal " in sandbox.called()


@pytest.mark.parametrize("crate", ENGINE_FREE_CRATES)
def test_rapier_under_an_engine_free_crate_fails_and_names_it(sandbox: Sandbox, crate: str) -> None:
    done = sandbox.check("--step", "rust-no-rapier", STUB_RAPIER_IN=crate)

    assert done.returncode == 2
    assert "rapier3d v0.36.1" in done.stdout
    assert f"{crate} depends on rapier3d" in done.stderr


def test_a_failing_cargo_tree_does_not_pass_for_a_clean_one(sandbox: Sandbox) -> None:
    done = sandbox.check("--step", "rust-no-rapier", STUB_FAIL="^cargo tree")

    assert done.returncode == 2
    assert "cargo tree failed for nl-rules" in done.stderr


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

    assert jobs == {**all_jobs("false"), "web": "true"}


def pushed(ref: str, **env: str) -> dict[str, str]:
    return {"GITHUB_EVENT_NAME": "push", "GITHUB_REF": f"refs/heads/{ref}", **env}


def test_a_commit_green_on_the_shared_test_branch_skips_every_group_on_nightly(
    sandbox: Sandbox,
) -> None:
    older = sandbox.git("rev-parse", "HEAD")
    sandbox.write("python/module.py", "value = 2\n")
    tested = sandbox.commit("python")

    jobs = sandbox.github_jobs(**pushed("nightly", STUB_GREEN=older, STUB_GREEN_SHARED=tested))

    assert jobs == all_jobs("false")


def test_a_commit_not_green_on_the_shared_test_branch_is_tested_on_nightly(
    sandbox: Sandbox,
) -> None:
    older = sandbox.git("rev-parse", "HEAD")
    sandbox.git("checkout", "-q", "-b", "other")
    elsewhere = sandbox.commit("another card")
    sandbox.git("checkout", "-q", "work")
    sandbox.write("web/src/a.ts", "")
    sandbox.commit("pushed straight to nightly")

    jobs = sandbox.github_jobs(**pushed("nightly", STUB_GREEN=older, STUB_GREEN_SHARED=elsewhere))

    assert jobs == {**all_jobs("false"), "web": "true"}


def test_the_shared_test_branch_compares_with_a_green_commit(sandbox: Sandbox) -> None:
    green = sandbox.git("rev-parse", "HEAD")
    sandbox.write("web/src/a.ts", "")
    sandbox.commit("web only")

    jobs = sandbox.github_jobs(**pushed("nightwatch/test", STUB_GREEN=green))

    assert jobs == {**all_jobs("false"), "web": "true"}
    branches = re.findall(r"gh run list .*?--branch (\S+)", sandbox.called())
    assert branches == ["nightwatch/test", "nightly"]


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


@pytest.mark.parametrize(("base", "docker"), [("main", "true"), ("nightly", "false")])
def test_a_pull_request_compares_with_its_merge_base_and_builds_the_images_for_main(
    sandbox: Sandbox, base: str, docker: str
) -> None:
    sandbox.git("update-ref", f"refs/remotes/origin/{base}", "HEAD")
    sandbox.write("python/module.py", "value = 2\n")
    sandbox.commit("python only")

    jobs = sandbox.github_jobs(GITHUB_EVENT_NAME="pull_request", GITHUB_BASE_REF=base)

    assert jobs == {**all_jobs("false"), "python": "true", "mujoco": "true", "docker": docker}


def run_commands(job: dict) -> str:
    """What the job runs. One that calls another workflow has no steps of its own."""
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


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
        for signature in sorted({text for texts in SIGNATURES.values() for text in texts})
        if signature in own_commands(job)
    ]
    assert not written, "; ".join(written)


def test_each_job_calls_its_steps() -> None:
    called = {
        name: set(re.findall(r"scripts/check\.sh --step ([\w-]+)", run_commands(job)))
        for name, job in WORKFLOW["jobs"].items()
    }

    assert called == JOB_STEPS
    assert set().union(*called.values()) == set(SIGNATURES) - LOCAL_ONLY_STEPS - DAILY_STEPS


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


def groups_of(part: str) -> list[str]:
    return [group for group, parts in GROUPS.items() if part in parts]


PARTS = sorted({part for parts in GROUPS.values() for part in parts})


def evaluate(expression: str, results: dict[str, str], answers: dict[str, str]) -> bool:
    """A GitHub expression of `needs.<job>.result` and `needs.changes.outputs.<group>`."""
    text = " ".join(expression.split()).removeprefix("${{").removesuffix("}}").strip()
    text = text.replace("!cancelled()", "True").replace("&&", "and").replace("||", "or")
    text = re.sub(r"needs\.changes\.outputs\.(\w+)", lambda m: repr(answers[m[1]]), text)
    text = re.sub(r"needs\.([\w-]+)\.result", lambda m: repr(results[m[1]]), text)
    return eval(text)


@pytest.mark.parametrize("part", PARTS)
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
    part: str, result: str, answer: str, runs: bool
) -> None:
    job = WORKFLOW["jobs"][part]
    condition = job["if"].removeprefix("${{").strip()

    assert condition.startswith("!cancelled() && (")
    assert "changes" in needs_of(job)
    for group in groups_of(part):
        # The other groups' answers are false, so this group's alone must start the job.
        answers = {**all_jobs("false"), group: answer}
        assert evaluate(job["if"], {"changes": result}, answers) is runs


@pytest.mark.parametrize("group", JOBS)
def test_a_required_name_waits_for_its_whole_group_and_always_reports(group: str) -> None:
    job = WORKFLOW["jobs"][group]

    assert job["needs"] == ["changes", *GROUPS[group]]
    assert job["if"] == "always()"
    # `docker` has a test of its own for its name.
    assert group == "docker" or "name" not in job
    assert job["steps"][-1]["run"].splitlines()[-1] == 'test "$PASSED" = true'
    assert not any("continue-on-error" in step for step in job["steps"])


def test_only_runs_for_main_report_the_required_docker_name() -> None:
    """A push to nightly can skip the images, and a pull request to main has the same commit."""
    assert WORKFLOW["jobs"]["docker"]["name"] == (
        "${{ (github.ref == 'refs/heads/main' || github.base_ref == 'main')"
        " && 'docker' || 'docker (not for main)' }}"
    )


@pytest.mark.parametrize("group", JOBS)
def test_a_group_passes_only_if_every_part_passed_or_the_change_cannot_break_it(
    group: str,
) -> None:
    (step,) = WORKFLOW["jobs"][group]["steps"]
    good = dict.fromkeys(["changes", *GROUPS[group]], "success")
    skipped = {**dict.fromkeys(GROUPS[group], "skipped"), "changes": "success"}

    def passes(results: dict[str, str], answer: str) -> bool:
        return evaluate(step["env"]["PASSED"], results, all_jobs(answer))

    assert passes(good, "true")
    assert passes(skipped, "false")
    assert not passes(skipped, "true")
    # Everything runs when the first job failed, and then the parts alone decide.
    assert passes({**good, "changes": "failure"}, "")
    assert not passes({**skipped, "changes": "failure"}, "")
    assert not passes({**skipped, "changes": "cancelled"}, "false")
    for part in GROUPS[group]:
        for result in ["failure", "cancelled", "skipped"]:
            assert not passes({**good, part: result}, "true"), f"{part} {result}"


def test_every_job_is_in_a_group_or_runs_always() -> None:
    assert set(WORKFLOW["jobs"]) == {"changes", "secrets", *GROUPS, *PARTS}


def shards_of(job: str) -> int:
    """How many shards a job has, after checking that they are all there."""
    strategy = WORKFLOW["jobs"][job]["strategy"]
    shards = strategy["matrix"]["shard"]
    assert strategy["fail-fast"] is False
    assert "max-parallel" not in strategy
    assert shards == list(range(1, len(shards) + 1))
    # The total is the matrix's own length, so the two cannot differ.
    assert WORKFLOW["jobs"][job]["env"] == {
        "NINELIVES_SHARD": "${{ matrix.shard }}/${{ strategy.job-total }}"
    }
    return len(shards)


def test_every_shard_of_a_split_job_runs() -> None:
    split = {name for name, job in WORKFLOW["jobs"].items() if "strategy" in job}

    assert split == {"pytest", "web-e2e"}
    assert all(shards_of(job) > 1 for job in split)


def needs_of(job: dict) -> list[str]:
    needs = job.get("needs", [])
    return [needs] if isinstance(needs, str) else needs


def at_once(names: list[str]) -> int:
    """The most of these jobs that GitHub can have at work together. One that waits for another
    takes its place, if nothing else waits for the same one."""
    size = {name: shards_of(name) if "strategy" in WORKFLOW["jobs"][name] else 1 for name in names}
    waited_for = [
        name for job in names for name in needs_of(WORKFLOW["jobs"][job]) if name in names
    ]
    assert len(set(waited_for)) == len(waited_for)
    assert all(size[name] == 1 for name in waited_for)
    return sum(size.values()) - len(waited_for)


def test_a_push_starts_no_more_jobs_than_run_at_once() -> None:
    """`changes` has ended by then, and the gathering jobs wait for the rest."""
    checks = at_once(["secrets", *(part for part in PARTS if part != "docker-images")])
    images = len(IMAGES["jobs"])

    assert checks + images <= JOBS_AT_ONCE
    # The same push starts daily.yml: one job at a time, and the images last.
    assert checks + max(1, images) <= JOBS_AT_ONCE
    order = ["holes", "cpp-memory", "docker-due", "docker-images", "docker-passed"]
    assert list(DAILY["jobs"]) == order
    for before, job in pairwise(order):
        assert before in needs_of(DAILY["jobs"][job])


def test_a_daily_failure_stops_no_later_check() -> None:
    """Without a status function, a job is skipped when any job before it failed."""
    for name, job in DAILY["jobs"].items():
        assert name == "holes" or "!cancelled()" in job["if"]


@pytest.mark.parametrize("count", [1, shards_of("pytest"), 7])
def test_every_python_test_file_is_in_exactly_one_shard(count: int) -> None:
    files = sorted(TESTS_DIR.rglob("test_*.py"))

    shards = deal(files, count)

    assert sorted(file for shard in shards for file in shard) == files
    assert all(shards)
    # pytest also collects *_test.py, which the shards would miss.
    assert list(TESTS_DIR.rglob("*_test.py")) == []
    assert {file.parent for file in files} == {TESTS_DIR}


def test_the_shards_take_about_the_same_time() -> None:
    files = list(TESTS_DIR.glob("test_*.py"))
    times = [sum(map(seconds, shard)) for shard in deal(files, shards_of("pytest"))]

    assert max(times) - min(times) <= 10
    assert set(SECONDS) <= {file.name for file in files}


def test_the_shards_of_a_step_run_every_file_once(sandbox: Sandbox) -> None:
    sandbox.write("python/tests/shards.py", (TESTS_DIR / "shards.py").read_text())
    names = [f"test_{letter}.py" for letter in "abcdefg"]
    for name in names:
        sandbox.write(f"python/tests/{name}", "")
    sandbox.stub(sandbox.root / ".venv/bin/python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')

    for shard in ["1/3", "2/3", "3/3"]:
        done = sandbox.check("--step", "mujoco-pytest", NINELIVES_SHARD=shard)
        assert done.returncode == 0, done.stdout + done.stderr

    calls = [line for line in sandbox.called().splitlines() if line.startswith("pytest ")]
    assert len(calls) == 3
    assert sorted(word for call in calls for word in call.split()[1:]) == [
        f"python/tests/{name}" for name in names
    ]


@pytest.mark.parametrize("shard", ["0/4", "5/4", "2", "a/b"])
def test_a_shard_that_does_not_exist_fails(sandbox: Sandbox, shard: str) -> None:
    shutil.copytree(TESTS_DIR, sandbox.root / "python/tests", ignore=shutil.ignore_patterns("data"))
    sandbox.stub(sandbox.root / ".venv/bin/python", f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')

    done = sandbox.check("--step", "mujoco-pytest", NINELIVES_SHARD=shard)

    assert done.returncode != 0
    assert "a shard is written like 2/4" in done.stderr
    assert "pytest" not in sandbox.called()


def test_a_shard_of_the_browser_tests_goes_through_the_script_that_deals_them(
    sandbox: Sandbox,
) -> None:
    whole = sandbox.check("--step", "web-e2e")
    part = sandbox.check("--step", "web-e2e", NINELIVES_SHARD="2/8")

    assert whole.returncode == part.returncode == 0, whole.stderr + part.stderr
    assert "npm run test:e2e\n" in sandbox.called()
    assert "node scripts/e2e-shard.mjs 2/8\n" in sandbox.called()


def test_the_two_halves_of_the_rust_tests_are_the_whole_workspace(sandbox: Sandbox) -> None:
    for step in ["rust-test-control", "rust-test-rest"]:
        assert sandbox.check("--step", step).returncode == 0

    assert sandbox.called().splitlines() == [
        "cargo test -p nl-control --locked",
        "cargo test --workspace --exclude nl-control --locked",
    ]


def test_the_browser_tests_keep_the_debug_checks() -> None:
    profile = tomllib.loads((REPO / "Cargo.toml").read_text())["profile"]["wasm-e2e"]

    assert profile["inherits"] == "dev"
    assert not {"debug-assertions", "overflow-checks"} & set(profile)


def concurrency_group(ref: str, run_id: str, sha: str) -> str:
    """The workflow's group for a run. Python's `and` and `or` return what GitHub's do."""
    expression = re.findall(r"\$\{\{(.*?)\}\}", WORKFLOW["concurrency"]["group"])[1]
    text = expression.strip().replace("&&", "and").replace("||", "or")
    for name, value in {"ref": ref, "run_id": run_id, "sha": sha}.items():
        text = text.replace(f"github.{name}", repr(value))
    return eval(text)


@pytest.mark.parametrize(
    ("ref", "group"),
    [
        ("refs/heads/nightwatch/test", "a1"),
        ("refs/heads/main", "7"),
        ("refs/heads/nightly", "refs/heads/nightly"),
        ("refs/pull/3/merge", "refs/pull/3/merge"),
    ],
)
def test_only_the_shared_test_branch_has_a_group_for_each_commit(ref: str, group: str) -> None:
    assert WORKFLOW["concurrency"]["group"].startswith("${{ github.workflow }}-${{ ")
    assert concurrency_group(ref, run_id="7", sha="a1") == group


def test_pushes_to_the_shared_test_branch_start_ci() -> None:
    triggers = WORKFLOW[True]  # YAML reads the key `on` as true.

    assert triggers["push"]["branches"] == ["main", "nightly", "nightwatch/test"]


def test_only_the_main_and_shared_test_branches_write_caches() -> None:
    main = "github.ref == 'refs/heads/main'"
    nightly = "github.ref == 'refs/heads/nightly'"
    shared = "github.ref == 'refs/heads/nightwatch/test'"
    assert WORKFLOW["env"]["SAVE_CACHES"] == f"${{{{ {main} || {nightly} || {shared} }}}}"
    for name, job in WORKFLOW["jobs"].items():
        for step in job.get("steps", []):
            for key, value in step.get("with", {}).items():
                if key.startswith("save"):
                    assert "env.SAVE_CACHES" in value, name
            if step.get("uses", "").startswith("actions/cache/save@"):
                assert "env.SAVE_CACHES == 'true'" in step["if"], name
            # These write whenever their job passes.
            assert not step.get("uses", "").startswith(("actions/cache@", "Swatinem/")), name
    assert WORKFLOW["jobs"]["docker-images"]["with"] == {"save": f"${{{{ {main} || {shared} }}}}"}
    assert DAILY["jobs"]["docker-images"]["with"] == {"save": True}
    for job in IMAGES["jobs"].values():
        assert job["env"]["SAVE_CACHES"] == "${{ inputs.save }}"
        for step in job["steps"]:
            written = step.get("with", {}).get("cache-to")
            assert written is None or "env.SAVE_CACHES == 'true' &&" in written


def test_no_action_of_this_repository_calls_another() -> None:
    """Inside a second action, a step that saves a cache when the job ends loses its inputs
    (github.com/actions/runner/issues/2009), so rust-cache would save in every job."""
    actions = sorted((REPO / ".github" / "actions").glob("*/action.yml"))

    assert actions
    for path in actions:
        steps = yaml.safe_load(path.read_text())["runs"]["steps"]
        assert not [step for step in steps if step.get("uses", "").startswith("./")], path


def test_a_step_that_sets_up_a_tool_says_so_in_its_name() -> None:
    # An outside watcher re-runs a failed job by itself when the step's name starts "set up ".
    used = [
        step
        for workflow in (WORKFLOW, DAILY, IMAGES)
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("./.github/actions/setup-")
    ]

    assert used
    for step in used:
        assert step.get("name", "").startswith("Set up "), step


def test_a_cached_module_is_the_one_a_build_would_make() -> None:
    """The pytest jobs skip a build only on an exact hit, of a key that holds all it is built
    from: what the crates include lies in configs/, courses/ and models/."""

    def cached(job: str, action: str) -> dict[str, str]:
        return {
            step["with"]["path"]: step["with"]["key"]
            for step in WORKFLOW["jobs"][job]["steps"]
            if step.get("uses", "").startswith(action)
        }

    read = cached("pytest", "actions/cache/restore@")
    assert read == cached("cpp-test", "actions/cache/save@")
    assert set(read) == {"target/pymod/mod", "build/cpp/python"}
    sources = {
        "target/pymod/mod": ["crates/**", "Cargo.toml", "Cargo.lock", "rust-toolchain.toml"],
        "build/cpp/python": ["cpp/**"],
    }
    included = {
        f"{folder}/**"
        for file in (REPO / "crates").rglob("*.rs")
        for folder in re.findall(r'include_\w+!\("(?:\.\./)+(\w+)/', file.read_text())
        if (REPO / folder).is_dir()
    }
    assert {"configs/**", "courses/**", "models/**"} <= included
    sources["target/pymod/mod"] += sorted(included)
    for path, key in read.items():
        output = {"target/pymod/mod": "rust", "build/cpp/python": "cpp"}[path]
        assert key == f"${{{{ steps.keys.outputs.{output} }}}}"
        (script,) = MODULE_KEYS["runs"]["steps"]
        hashed = script["env"][output.upper()]
        for source in [*sources[path], "python/requirements-dev.lock", "scripts/check.sh"]:
            assert f"'{source}'" in hashed, f"{path} {source}"
    assert "restore-keys" not in str(WORKFLOW["jobs"]["pytest"])

    skipped = {
        step["run"]: step["if"]
        for step in WORKFLOW["jobs"]["pytest"]["steps"]
        if "run" in step and "if" in step
    }
    assert skipped == {
        "scripts/check.sh --step python-module": "steps.rust-module.outputs.cache-hit != 'true'",
        "scripts/check.sh --step cpp-build": "steps.cpp-module.outputs.cache-hit != 'true'",
    }
    # The job that writes them builds them itself, every time.
    assert not [
        step
        for step in WORKFLOW["jobs"]["cpp-test"]["steps"]
        if "if" in step and re.search("python-module|cpp-build", step.get("run", ""))
    ]


def test_a_cached_module_is_keyed_by_what_can_import_it(tmp_path: Path) -> None:
    """A key that exists is never overwritten: without the Python version and the Ubuntu release
    in it, a shard would go on restoring a module it cannot import."""
    (step,) = MODULE_KEYS["runs"]["steps"]
    dpkg = tmp_path / "dpkg-query"
    dpkg.write_text('#!/bin/sh\necho "$STUB_PACKAGES"\n')
    dpkg.chmod(0o755)

    def keys(python: str = "3.12.1", release: str = "ubuntu24", packages: str = "a_1-") -> dict:
        output = tmp_path / "output"
        output.write_text("")
        subprocess.run(
            ["bash", "-eo", "pipefail", "-c", step["run"]],
            check=True,
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "PYTHON": python,
                "ImageOS": release,
                "STUB_PACKAGES": packages,
                "RUST": "rust-files",
                "CPP": "cpp-files",
                "GITHUB_OUTPUT": str(output),
            },
        )
        return dict(line.split("=", 1) for line in output.read_text().splitlines())

    first = keys()
    for other in [keys(python="3.13.0"), keys(release="ubuntu26")]:
        assert all(first[name] != other[name] for name in ["rust", "cpp"])
    upgraded = keys(packages="a_2-")
    assert upgraded["cpp"] != first["cpp"] and upgraded["rust"] == first["rust"]
    assert keys(python="3.12.2") == first

    # Both jobs ask the one action, for the Python they set up.
    for job in ["pytest", "cpp-test"]:
        steps = WORKFLOW["jobs"][job]["steps"]
        uses = [step.get("uses", "") for step in steps]
        python = steps[uses.index("./.github/actions/setup-python")]
        asked = steps[uses.index("./.github/actions/module-cache-keys")]
        assert asked["id"] == "keys" and python["id"] == "python"
        assert asked["with"] == {"python-version": "${{ steps.python.outputs.python-version }}"}
        assert uses.index("./.github/actions/install-debs") < steps.index(asked)
    # A restored Rust module needs no Rust, so it is looked for first.
    names = [step.get("id") or step.get("uses") for step in WORKFLOW["jobs"]["pytest"]["steps"]]
    assert names.index("rust-module") < names.index("./.github/actions/setup-rust")


def test_the_images_are_built_in_two_jobs_from_the_files_railway_builds() -> None:
    files = {
        name: {
            step["with"].get("file", "Dockerfile")
            for step in job["steps"]
            if step.get("uses", "").startswith("docker/build-push-action@")
        }
        for name, job in IMAGES["jobs"].items()
    }

    assert files == {"sharing": {"deploy/moments.Dockerfile"}, "game": {"Dockerfile"}}
    assert "continue-on-error" not in str(IMAGES)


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


@pytest.mark.parametrize("arguments", [[], ["--all"]])
def test_secrets_are_scanned_first_even_for_a_docs_change(
    sandbox: Sandbox, arguments: list[str]
) -> None:
    sandbox.write("docs/notes.md", "words\n")

    done = sandbox.check(*arguments)

    assert done.returncode == 0, done.stdout + done.stderr
    assert sandbox.called().startswith("gitleaks git --redact ")
    assert done.stdout.index("-- secrets") == done.stdout.index("-- ")


def test_the_scan_leaves_the_index_and_the_object_store_as_they_were(sandbox: Sandbox) -> None:
    sandbox.write("python/staged.py", "staged = 1\n")
    sandbox.git("add", "-A")
    sandbox.write("python/untracked.py", "untracked = 1\n")
    before = sandbox.git("count-objects", "-v"), sandbox.git("status", "--porcelain")

    done = sandbox.check("--step", "secrets")

    assert done.returncode == 0, done.stdout + done.stderr
    assert (sandbox.git("count-objects", "-v"), sandbox.git("status", "--porcelain")) == before


def test_a_scan_that_could_not_read_the_change_fails(sandbox: Sandbox) -> None:
    sandbox.stub(
        sandbox.tool_folder("gitleaks") / "gitleaks",
        "#!/bin/sh\necho '12:00PM ERR [git] fatal: bad revision'\necho 'INF no leaks found'\n",
    )

    done = sandbox.check("--step", "secrets")

    assert done.returncode == 2
    assert "was not scanned" in done.stderr


def without_tool(sandbox: Sandbox, tool: str) -> Path:
    folder = sandbox.tool_folder(tool)
    shutil.rmtree(folder)
    return folder


@pytest.mark.parametrize(
    ("step", "tool"),
    [("secrets", "gitleaks"), ("holes", "osv-scanner"), ("python-types", "node")],
)
def test_a_failed_download_is_not_run_here_and_a_failure_on_github(
    sandbox: Sandbox, step: str, tool: str
) -> None:
    without_tool(sandbox, tool)

    here = sandbox.check("--step", step, STUB_FAIL="^curl")
    on_github = sandbox.check("--step", step, STUB_FAIL="^curl", GITHUB_ACTIONS="true")

    assert here.returncode == 0, here.stdout + here.stderr
    assert f"NOT RUN {step}: could not download https://" in here.stdout
    assert on_github.returncode != 0
    assert "could not download" in on_github.stderr


def test_a_tool_that_was_not_downloaded_shows_in_the_summary(sandbox: Sandbox) -> None:
    without_tool(sandbox, "gitleaks")

    done = sandbox.check("--all", STUB_FAIL="^curl")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "NOT RUN secrets: could not download" in done.stdout.split("Left to GitHub")[0]


@pytest.mark.parametrize("github", ["", "true"])
def test_a_tool_with_a_wrong_checksum_is_refused_and_not_kept(
    sandbox: Sandbox, github: str
) -> None:
    folder = without_tool(sandbox, "gitleaks")
    sandbox.stub(
        sandbox.stubs / "curl",
        '#!/bin/sh\nwhile [ "$1" != -o ]; do shift; done\necho tampered >"$2"\n',
    )

    done = sandbox.check("--step", "secrets", GITHUB_ACTIONS=github)

    assert done.returncode == 2
    assert "wrong checksum" in done.stderr
    assert "NOT RUN" not in done.stdout
    assert list(folder.parent.glob("gitleaks-*")) == []
    assert list(folder.parent.glob(".fetch.*")) == []


@pytest.mark.parametrize("tool", sorted(PINNED_TOOLS))
def test_every_tool_is_pinned_for_linux_too(sandbox: Sandbox, tool: str) -> None:
    sandbox.stub(
        sandbox.stubs / "uname",
        '#!/bin/sh\nif [ "$1" = -s ]; then echo Linux; else echo x86_64; fi\n',
    )

    done = sandbox.check("--tool-folder", tool)

    assert done.returncode == 0, done.stderr
    assert f"/.cache/ninelives-tools/{tool}-" in done.stdout


def test_a_machine_without_pinned_tools_is_named(sandbox: Sandbox) -> None:
    sandbox.stub(sandbox.stubs / "uname", "#!/bin/sh\necho sparc\n")

    done = sandbox.check("--step", "secrets")

    assert done.returncode == 2
    assert "no pinned tools for sparc-sparc" in done.stderr


def test_types_never_write_the_baseline(sandbox: Sandbox) -> None:
    done = sandbox.check("--step", "python-types")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "--baselinemode=discard" in sandbox.called()


@pytest.mark.parametrize(
    "scanner",
    ["exit 127", "echo 'Scanned /x/Cargo.lock file and found 0 packages'"],
)
def test_a_scanner_error_or_a_lock_file_with_no_packages_fails(
    sandbox: Sandbox, scanner: str
) -> None:
    sandbox.stub(sandbox.tool_folder("osv-scanner") / "osv-scanner", f"#!/bin/sh\n{scanner}\n")

    done = sandbox.check("--step", "holes")

    assert done.returncode != 0


def test_daily_runs_both_checks_with_the_days_seed(sandbox: Sandbox) -> None:
    today = f"{datetime.now(UTC):%Y%m%d}"

    done = sandbox.check("daily")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "osv-scanner scan source" in sandbox.called()
    assert "-DNINELIVES_SANITIZE=ON" in sandbox.called()
    log = (sandbox.root / "build/check/cpp-memory.log").read_text()
    assert f"repeat: NINELIVES_TEST_SEED={today} scripts/check.sh --step cpp-sanitize" in log


def test_a_daily_failure_is_repeated_with_its_seed(sandbox: Sandbox) -> None:
    done = sandbox.check("daily", STUB_FAIL="^ctest", NINELIVES_TEST_SEED="20260101")

    assert done.returncode == 1
    assert "repeat: NINELIVES_TEST_SEED=20260101 scripts/check.sh --step cpp-memory" in done.stdout
    assert "Left to GitHub" not in done.stdout


def test_daily_starts_on_pushes_to_nightly_one_run_at_a_time() -> None:
    assert DAILY["name"] == "Daily"
    assert DAILY[True] == {"push": {"branches": ["nightly"]}}
    assert DAILY["concurrency"] == {"group": "${{ github.workflow }}", "cancel-in-progress": False}


@pytest.mark.parametrize("job", sorted(DAILY_STEPS))
def test_a_daily_job_runs_until_it_has_passed_that_day(job: str) -> None:
    today, passed, *rest = DAILY["jobs"][job]["steps"]

    assert today["run"] == 'echo "date=$(date -u +%Y%m%d)" >> "$GITHUB_OUTPUT"'
    assert passed["uses"].startswith("actions/cache@")
    assert passed["with"] == {
        "path": ".daily-passed",
        "key": f"daily-{job}-${{{{ steps.{today['id']}.outputs.date }}}}",
    }
    # Every later step is skipped on a hit, and none runs after a failed one.
    assert {step["if"] for step in rest} == {f"steps.{passed['id']}.outputs.cache-hit != 'true'"}
    assert not any("continue-on-error" in step for step in rest)
    assert rest[-1]["run"] == f"touch {passed['with']['path']}"
    assert re.findall(r"scripts/check\.sh --step ([\w-]+)", run_commands(DAILY["jobs"][job])) == [
        job
    ]


def test_the_images_are_built_once_a_day() -> None:
    jobs = DAILY["jobs"]
    assert set(jobs) == {*DAILY_STEPS, "docker-due", "docker-images", "docker-passed"}
    today, passed = jobs["docker-due"]["steps"]
    mark, save = jobs["docker-passed"]["steps"]

    assert today["run"] == 'echo "date=$(date -u +%Y%m%d)" >> "$GITHUB_OUTPUT"'
    assert jobs["docker-due"]["outputs"]["passed"] == "${{ steps.passed.outputs.cache-hit }}"
    assert jobs["docker-images"]["needs"] == "docker-due"
    assert jobs["docker-images"]["if"] == (
        "${{ !cancelled() && needs.docker-due.result == 'success'"
        " && needs.docker-due.outputs.passed != 'true' }}"
    )
    assert jobs["docker-images"]["uses"] == WORKFLOW["jobs"]["docker-images"]["uses"]
    assert "docker-images" in jobs["docker-passed"]["needs"]
    assert jobs["docker-passed"]["if"] == (
        "${{ !cancelled() && needs.docker-images.result == 'success' }}"
    )
    assert mark["run"] == f"touch {passed['with']['path']}"
    assert save["with"]["path"] == passed["with"]["path"]
    assert passed["with"]["key"] == "daily-docker-${{ steps.today.outputs.date }}"
    assert save["with"]["key"] == "daily-docker-${{ needs.docker-due.outputs.date }}"


def test_the_daily_seed_is_the_date_of_the_cache_entry() -> None:
    steps = DAILY["jobs"]["cpp-memory"]["steps"]
    (seeded,) = [step for step in steps if "cpp-memory" in step.get("run", "")]

    assert seeded["env"] == {"NINELIVES_TEST_SEED": "${{ steps.today.outputs.date }}"}


def test_the_secrets_job_is_never_skipped() -> None:
    job = WORKFLOW["jobs"]["secrets"]

    assert not {"if", "needs"} & set(job)
    assert not [step for step in job["steps"] if "if" in step]
    assert job["steps"][0]["with"]["fetch-depth"] == 0
    assert job["permissions"] == {"contents": "read", "actions": "read"}


def device(sandbox: Sandbox, *paths: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Runs --device on a change of the given files."""
    for path in paths:
        sandbox.write(path, "changed = 1\n")
    return sandbox.check("--device", **env)


def steps_run(done: subprocess.CompletedProcess[str]) -> list[str]:
    assert done.returncode == 0, done.stdout + done.stderr
    return re.findall(r"^-- ([\w-]+)$", done.stdout, re.MULTILINE)


def test_device_checks_a_changed_crate(sandbox: Sandbox) -> None:
    sandbox.write("crates/nl-sim/Cargo.toml", "")

    done = device(sandbox, "crates/nl-sim/src/lib.rs")

    assert steps_run(done) == ["secrets", "rust-format", "rust-clippy", "device-rust-test"]
    calls = sandbox.called()
    assert "cargo fmt --all -- --check" in calls
    assert "cargo clippy --workspace --all-targets --locked" in calls
    assert re.findall(r"^cargo test .*$", calls, re.MULTILINE) == ["cargo test -p nl-sim --locked"]
    assert "npm" not in calls and "pytest" not in calls


def test_device_checks_only_format_and_lints_for_the_workspace_files(sandbox: Sandbox) -> None:
    done = device(sandbox, "Cargo.lock")

    assert steps_run(done) == ["secrets", "rust-format", "rust-clippy"]


def test_device_checks_a_changed_module_and_test_after_building(sandbox: Sandbox) -> None:
    sandbox.write("python/tests/test_env.py", "")
    sandbox.write("python/tests/test_other.py", "")
    sandbox.git("add", "-A")
    sandbox.commit("tests")
    sandbox.git("branch", "-f", "nightly")

    done = device(sandbox, "python/ninelives/env.py", "python/tests/test_new.py")

    assert steps_run(done) == [
        "secrets",
        "python-ruff",
        "python-types",
        "python-module",
        "cpp-build",
        "device-pytest",
    ]
    calls = sandbox.called()
    assert re.findall(r"^pytest .*$", calls, re.MULTILINE) == [
        "pytest python/tests/test_env.py python/tests/test_new.py"
    ]
    assert "cargo" not in calls and "npm" not in calls


def test_device_builds_nothing_for_python_without_tests(sandbox: Sandbox) -> None:
    done = device(sandbox, "python/ninelives/untested.py")

    assert steps_run(done) == ["secrets", "python-ruff", "python-types"]


def test_device_checks_the_web_lint_and_types(sandbox: Sandbox) -> None:
    done = device(sandbox, "web/src/a.ts")

    assert steps_run(done) == ["secrets", "web-install", "web-lint", "web-wasm", "web-types"]
    calls = sandbox.called()
    assert "npm run lint" in calls
    assert "npm exec --no -- tsc -p tsconfig.json\n" in calls
    assert "npm exec --no -- tsc -p tsconfig.node.json\n" in calls
    assert "npm ci" not in calls and "cargo" not in calls and "pytest" not in calls


def test_device_installs_the_web_packages_that_are_missing(sandbox: Sandbox) -> None:
    (sandbox.root / "web" / "node_modules" / ".package-lock.json").unlink()

    sandbox.write("web/src/a.ts", "")
    sandbox.check("--device")

    assert "npm ci --no-audit --no-fund" in sandbox.called()


def test_device_only_scans_a_docs_change(sandbox: Sandbox) -> None:
    done = device(sandbox, "docs/notes.md")

    assert steps_run(done) == ["secrets"]


def test_device_sees_a_committed_change(sandbox: Sandbox) -> None:
    sandbox.write("web/src/a.ts", "")
    sandbox.commit("web")

    assert "web-lint" in steps_run(sandbox.check("--device"))


def test_device_fails_when_the_secrets_scan_could_not_run(sandbox: Sandbox) -> None:
    without_tool(sandbox, "gitleaks")

    done = device(sandbox, "docs/notes.md", STUB_FAIL="^curl")

    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAILED secrets" in done.stdout
    assert "could not download" in done.stdout
    # `--step secrets` would exit 0 here, so the repeat line must not name it.
    repeat = next(line for line in done.stdout.splitlines() if "repeat:" in line)
    assert repeat.endswith("scripts/check.sh --device")
    assert "--step" not in repeat


def test_device_reports_a_failed_check(sandbox: Sandbox) -> None:
    done = device(sandbox, "web/src/a.ts", STUB_FAIL="npm run lint")

    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAILED web-lint" in done.stdout

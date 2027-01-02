"""Small git repositories that hold scripts/check.sh, for the tests of it. `Repository` runs
the real tools; `Sandbox` puts stand-ins in their place.
"""

import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "check.sh"

# One stand-in for every tool: it logs the call, and fails with a long log if asked to.
STUB = """#!/usr/bin/env bash
name=$(basename "$0")
echo "$name $*" >>"$STUB_CALLS"
case "$name $*" in
  "node --version") echo "${STUB_NODE:-v22.18.0}"; exit 0 ;;
  "gh run list"*"--branch nightwatch/test "*)
    printf '%s\\n' ${STUB_GREEN_SHARED:-}; exit "${STUB_GH_STATUS:-0}" ;;
  "gh run list"*) printf '%s\\n' ${STUB_GREEN:-}; exit "${STUB_GH_STATUS:-0}" ;;
  "docker info")
    if [ -n "${STUB_DOCKER_HANGS:-}" ]; then exec sleep 60; fi
    exit "${STUB_DOCKER_STATUS:-0}" ;;
  "cargo tree -p ${STUB_RAPIER_IN:-} "*) echo "└── rapier3d v0.36.1" ;;
esac
if [ -n "${STUB_FAIL:-}" ] && grep -qE -- "$STUB_FAIL" <<<"$name $*"; then
  for line in $(seq 1 400); do echo "error line $line of $name, padded to be long enough"; done
  echo "last line of $name $1"
  exit 1
fi
"""
# curl is among them so that no stand-in test ever downloads.
TOOLS = ["cargo", "cmake", "ctest", "node", "npm", "docker", "gh", "python3", "curl"]
VENV_TOOLS = ["python", "maturin", "pip", "ruff", "pytest"]
# The pinned tools of check.sh, and where each one's program is in its folder.
PINNED_TOOLS = {
    "gitleaks": "gitleaks",
    "osv-scanner": "osv-scanner",
    "node": "nodejs_wheel/bin/node",
    "basedpyright": "basedpyright/index.js",
}


class Repository:
    """A git repository holding the script, with `nightly` at its first commit."""

    def __init__(self, folder: Path) -> None:
        self.root = folder / "repo"
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("GITHUB_", "NINELIVES_", "STUB_", "GIT_"))
        }
        self.env.update(
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_AUTHOR_NAME="test",
            GIT_AUTHOR_EMAIL="test@example.invalid",
            GIT_COMMITTER_NAME="test",
            GIT_COMMITTER_EMAIL="test@example.invalid",
        )
        (self.root / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, self.root / "scripts" / "check.sh")
        self.write(".gitignore", ".venv/\nbuild/\nweb/node_modules/\n")

    def start(self) -> None:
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
            timeout=600,
        )


class Sandbox(Repository):
    """A repository where every tool is a stand-in that logs its calls."""

    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        self.calls = folder / "calls"
        self.stubs = folder / "tools"
        self.env.update(
            HOME=str(folder / "home"),
            PATH=f"{self.stubs}{os.pathsep}{os.environ['PATH']}",
            STUB_CALLS=str(self.calls),
        )
        for name in TOOLS:
            self.stub(self.stubs / name)
        for name in VENV_TOOLS:
            self.stub(self.root / ".venv" / "bin" / name)
        for tool, program in PINNED_TOOLS.items():
            self.stub(self.tool_folder(tool) / program)
        self.write("web/package-lock.json", "{}")
        self.write("web/node_modules/.package-lock.json", "{}")
        self.write("python/module.py", "value = 1\n")
        self.start()

    def stub(self, path: Path, script: str = STUB) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(script)
        path.chmod(0o755)

    def tool_folder(self, tool: str) -> Path:
        return Path(self.check("--tool-folder", tool).stdout.strip())

    def github_jobs(self, **env: str) -> dict[str, str]:
        output = self.root.parent / "github_output"
        output.write_text("")
        done = self.check("--github-jobs", GITHUB_OUTPUT=str(output), **env)
        assert done.returncode == 0, done.stdout + done.stderr
        return dict(line.split("=") for line in output.read_text().splitlines())

    def called(self) -> str:
        return self.calls.read_text() if self.calls.exists() else ""

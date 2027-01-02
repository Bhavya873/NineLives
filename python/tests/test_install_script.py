"""scripts/install.sh, and the CI jobs that run it. The script runs in a folder of its own, on a
PATH that holds only stand-ins and the few programs it reads text with, so a hidden tool is
really absent and any system can be stood in for.
"""

import re
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
RUST = tomllib.loads((REPO / "rust-toolchain.toml").read_text())["toolchain"]["channel"]
WORKFLOW = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text())
INSTALL_JOBS = ["install-linux", "install-macos"]

REAL_TOOLS = ["cat", "cp", "cut", "diff", "dirname", "grep", "mkdir", "sed"]
# One stand-in for every system tool, answering as the test's environment says.
TOOL = f"""#!/bin/bash
case "${{0##*/}} $*" in
  "uname -s") echo "$STUB_OS" ;;
  "uname -m") echo "$STUB_MACHINE" ;;
  "id -u") echo "${{STUB_UID:-0}}" ;;
  "brew --prefix") echo "$STUB_BREW" ;;
  "rustup toolchain list") echo "${{STUB_TOOLCHAINS:-{RUST}-a-host (active)}}" ;;
  "rustup which --toolchain {RUST} rustc")
    [ -z "${{STUB_NO_RUSTC:-}}" ] && echo "$STUB_TOOLCHAIN/rustc" ;;
  "rustc --version") echo "rustc ${{STUB_RUSTC:-{RUST}}} (0000000 2026-01-01)" ;;
  "cargo --version") echo "cargo ${{STUB_CARGO:-{RUST}}} (0000000 2026-01-01)" ;;
  "cmake --version") echo "cmake version ${{STUB_CMAKE:-3.28.3}}"; echo "CMake suite" ;;
  "node --version") echo "${{STUB_NODE:-v22.18.0}}" ;;
  "c++ "*" -E "*)
    read -r include
    [ -z "${{STUB_NO_HEADER:-}}" ] || [[ $include != *"$STUB_NO_HEADER"* ]] ;;
esac
"""
# The pinned toolchain's own rustc and cargo, whatever the ones on PATH say.
PINNED = f"""#!/bin/bash
echo "${{0##*/}} {RUST} (0000000 2026-01-01)"
"""
# Python, before and after it has made a venv: a copy of itself stands in .venv/bin.
PYTHON = """#!/bin/bash
here=$(dirname "$0")/..
case "$*" in
  *version_info*) [ -z "${STUB_OLD_PYTHON:-}" ] || [[ $0 == */.venv/* ]] ;;
  *ensurepip*) [ -z "${STUB_NO_VENV:-}" ] ;;
  *Python.h*) [ -z "${STUB_NO_PYTHON_HEADERS:-}" ] ;;
  "-m venv "*)
    mkdir -p "$3/bin" "$3/site"
    echo "home = stub" >"$3/pyvenv.cfg"
    cp "$0" "$3/bin/python"
    cp "$0" "$3/bin/pip" ;;
  *platlib*) echo "$here/site" ;;
  *"import pathlib, sys, ninelives"*) [ -f "$here/site/editable" ] ;;
  *load_mujoco_module*) [ -z "${STUB_IMPORT_FAILS:-}" ] ;;
  "-m pip "*)
    echo "pip $*" >>"$STUB_CALLS"
    case "$*" in
      *"-e python") echo >"$here/site/editable" ;;
      *--force-reinstall*) cp -R target/pymod/mod/ninelives_sim "$here/site/" ;;
    esac ;;
esac
"""
CHECK = """#!/bin/bash
echo "check.sh $2 $NINELIVES_VENV $NINELIVES_BUILD_DIR $RUSTUP_TOOLCHAIN" >>"$STUB_CALLS"
echo "$(command -v cargo) $(command -v rustc) ${CARGO:-} ${RUSTC:-}" >>"$STUB_CALLS.rust"
if [ "$2" = python-module ]; then
  mkdir -p target/pymod/mod/ninelives_sim target/pymod/wheels
  echo "${STUB_MODULE:-one}" >target/pymod/mod/ninelives_sim/module.so
  echo wheel >target/pymod/wheels/ninelives_sim-1-none-any.whl
fi
"""
SYSTEMS = {
    "macos": {"STUB_OS": "Darwin", "STUB_MACHINE": "arm64"},
    "ubuntu": {"STUB_OS": "Linux", "STUB_MACHINE": "x86_64"},
}
TOOLS = ["uname", "id", "c++", "make", "rustup", "cargo", "rustc", "cmake", "protoc", "node"]


@dataclass
class Machine:
    root: Path
    system: str

    def __post_init__(self) -> None:
        self.repo = self.root / "repo"
        self.path = self.root / "bin"
        self.brew = self.root / "brew"
        self.calls = self.root / "calls"
        self.toolchain = self.root / "toolchain"
        (self.repo / "scripts").mkdir(parents=True)
        self.path.mkdir()
        shutil.copy(REPO / "scripts" / "install.sh", self.repo / "scripts")
        shutil.copy(REPO / "rust-toolchain.toml", self.repo)
        self.program(self.repo / "scripts" / "check.sh", CHECK)
        (self.path / "bash").symlink_to("/bin/bash")
        for name in REAL_TOOLS:
            (self.path / name).symlink_to(shutil.which(name) or f"/usr/bin/{name}")
        for name in TOOLS + (["brew"] if self.system == "macos" else []):
            self.program(self.path / name, TOOL)
        self.program(self.path / "python3.12", PYTHON)
        for name in ["cargo", "rustc"]:
            self.program(self.toolchain / name, PINNED)
        release = self.root / "os-release"
        release.write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
        self.env = {
            **SYSTEMS[self.system],
            "PATH": str(self.path),
            "STUB_BREW": str(self.brew),
            "STUB_CALLS": str(self.calls),
            "STUB_TOOLCHAIN": str(self.toolchain),
            "NINELIVES_OS_RELEASE": str(release),
        }

    def program(self, path: Path, script: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(script)
        path.chmod(0o755)

    def hide(self, *names: str) -> None:
        for name in names:
            (self.path / name).unlink()

    def install(self, *arguments: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "scripts/install.sh", *arguments],
            cwd=self.repo,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def called(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def assert_built_with_the_pinned_rust(self) -> None:
        """Both builds found the toolchain's cargo and rustc, and no CARGO or RUSTC."""
        pinned = f"{self.toolchain / 'cargo'} {self.toolchain / 'rustc'}  "
        assert Path(f"{self.calls}.rust").read_text().splitlines() == [pinned, pinned]


@pytest.fixture
def macos(tmp_path: Path) -> Machine:
    return Machine(tmp_path, "macos")


@pytest.fixture
def ubuntu(tmp_path: Path) -> Machine:
    return Machine(tmp_path, "ubuntu")


def missing_tools(output: str) -> dict[str, list[str]]:
    """The lines to run under each "missing:" heading; those before the first are under ""."""
    tools: dict[str, list[str]] = {}
    name = ""
    for line in output.splitlines():
        if line.startswith("missing: "):
            name = line.removeprefix("missing: ")
        elif line.startswith("  run: "):
            tools.setdefault(name, []).append(line.removeprefix("  run: "))
    return tools


COMPILER = "a C++ compiler"
PYTHON_3_12 = "Python 3.12 (the lock files do not install on 3.11)"
PROTOBUF = "protobuf (protoc and its headers)"
ZSTD = "zstd (its headers)"
NODE = "Node 22.18 or newer, for the game"
TOOLCHAIN = f"rustup toolchain install --no-self-update {RUST}"
NODESOURCE = [
    "apt-get install -y ca-certificates curl gnupg",
    "curl -fsSL https://deb.nodesource.com/setup_22.x | bash -",
    "apt-get install -y nodejs",
]
HIDDEN = [
    # (what is hidden, what the script calls it, the lines on macOS, the lines on Ubuntu)
    (["c++"], COMPILER, ["xcode-select --install"], ["apt-get install -y g++"]),
    (["make"], "make", ["xcode-select --install"], ["apt-get install -y make"]),
    (
        ["rustup", "cargo", "rustc"],
        f"Rust {RUST}",
        ["brew install rustup", TOOLCHAIN],
        ["apt-get install -y ca-certificates rustup", TOOLCHAIN],
    ),
    (
        ["python3.12"],
        PYTHON_3_12,
        ["brew install python@3.12"],
        ["apt-get install -y python3.12 python3.12-venv python3.12-dev"],
    ),
    (
        ["cmake"],
        "CMake 3.25 or newer",
        ["brew install cmake"],
        ["apt-get install -y ca-certificates cmake"],
    ),
    (
        ["protoc"],
        PROTOBUF,
        ["brew install protobuf"],
        ["apt-get install -y libprotobuf-dev protobuf-compiler"],
    ),
    (["node"], NODE, ["brew install node"], NODESOURCE),
]


def assert_stopped(machine: Machine, done: subprocess.CompletedProcess[str]) -> None:
    assert done.returncode == 1, done.stdout + done.stderr
    assert "nothing was changed" in done.stderr
    assert not (machine.repo / ".venv").exists()
    assert machine.called() == []


def also_unchecked(hidden: list[str]) -> set[str]:
    """Without a compiler no header can be looked for, so the libraries are named too."""
    return {PROTOBUF, ZSTD} if "c++" in hidden else set()


@pytest.mark.parametrize(("hidden", "name", "brew_lines", "apt_lines"), HIDDEN)
def test_a_hidden_tool_on_macos_is_named_with_its_line(
    macos: Machine, hidden: list[str], name: str, brew_lines: list[str], apt_lines: list[str]
) -> None:
    macos.hide(*hidden)

    done = macos.install()

    assert_stopped(macos, done)
    tools = missing_tools(done.stderr)
    assert tools[name] == brew_lines
    assert set(tools) == {name} | also_unchecked(hidden)


@pytest.mark.parametrize(("hidden", "name", "brew_lines", "apt_lines"), HIDDEN)
def test_a_hidden_tool_on_ubuntu_is_named_with_its_line(
    ubuntu: Machine, hidden: list[str], name: str, brew_lines: list[str], apt_lines: list[str]
) -> None:
    ubuntu.hide(*hidden)

    done = ubuntu.install()

    assert_stopped(ubuntu, done)
    tools = missing_tools(done.stderr)
    assert tools[name] == apt_lines
    assert set(tools) == {"", name} | also_unchecked(hidden)
    assert tools[""] == ["apt-get update"]


@pytest.mark.parametrize(
    ("env", "name", "brew_line", "apt_line"),
    [
        (
            {"STUB_NO_HEADER": "zstd.h"},
            ZSTD,
            "brew install zstd",
            "apt-get install -y libzstd-dev",
        ),
        (
            {"STUB_NO_HEADER": "descriptor.pb.h"},
            PROTOBUF,
            "brew install protobuf",
            "apt-get install -y libprotobuf-dev protobuf-compiler",
        ),
        (
            {"STUB_NO_VENV": "1"},
            "Python's venv module",
            "brew install python@3.12",
            "apt-get install -y python3.12-venv",
        ),
        (
            {"STUB_NO_PYTHON_HEADERS": "1"},
            "Python's headers",
            "brew install python@3.12",
            "apt-get install -y python3.12-dev",
        ),
        (
            {"STUB_CMAKE": "3.24.9"},
            "CMake 3.25 or newer",
            "brew install cmake",
            "apt-get install -y ca-certificates cmake",
        ),
        ({"STUB_TOOLCHAINS": "1.98.1-a-host"}, f"Rust {RUST}", TOOLCHAIN, TOOLCHAIN),
    ],
)
@pytest.mark.parametrize("system", SYSTEMS)
def test_a_missing_part_or_an_old_version_is_named_with_its_line(
    tmp_path: Path, system: str, env: dict[str, str], name: str, brew_line: str, apt_line: str
) -> None:
    machine = Machine(tmp_path, system)

    done = machine.install(**env)

    assert_stopped(machine, done)
    assert missing_tools(done.stderr)[name] == [brew_line if system == "macos" else apt_line]


@pytest.mark.parametrize("version", ["v22.17.9", "v18.19.1", "garbage"])
def test_a_node_too_old_for_the_game_is_named(macos: Machine, version: str) -> None:
    done = macos.install(STUB_NODE=version)

    assert_stopped(macos, done)
    assert NODE in missing_tools(done.stderr)
    assert "integer expression" not in done.stderr


@pytest.mark.parametrize("other", ["STUB_RUSTC", "STUB_CARGO"])
def test_a_rust_without_rustup_must_have_the_pinned_version(ubuntu: Machine, other: str) -> None:
    ubuntu.hide("rustup")

    assert ubuntu.install().returncode == 0

    shutil.rmtree(ubuntu.repo / ".venv")
    ubuntu.calls.unlink()
    done = ubuntu.install(**{other: "1.98.1"})
    assert_stopped(ubuntu, done)
    assert f"Rust {RUST}" in missing_tools(done.stderr)


@pytest.mark.parametrize("system", SYSTEMS)
def test_another_rust_ahead_of_rustups_is_not_what_builds(tmp_path: Path, system: str) -> None:
    """As with Homebrew's `rust`, or any cargo before ~/.cargo/bin on PATH."""
    machine = Machine(tmp_path, system)

    done = machine.install(
        STUB_RUSTC="1.98.1", STUB_CARGO="1.98.1", RUSTC="/other/rustc", CARGO="/other/cargo"
    )

    assert done.returncode == 0, done.stdout + done.stderr
    machine.assert_built_with_the_pinned_rust()


def test_a_toolchain_that_rustup_cannot_run_stops_the_script(ubuntu: Machine) -> None:
    done = ubuntu.install(STUB_NO_RUSTC="1")

    assert done.returncode == 1
    assert f"rustup cannot find the rustc of Rust {RUST}" in done.stderr
    assert not (ubuntu.repo / ".venv").exists()
    assert ubuntu.called() == []


def test_every_missing_tool_is_named_at_once(ubuntu: Machine) -> None:
    ubuntu.hide("make", "cmake", "node", "protoc")

    done = ubuntu.install()

    assert_stopped(ubuntu, done)
    assert set(missing_tools(done.stderr)) == {"", "make", "CMake 3.25 or newer", PROTOBUF, NODE}
    assert "4 missing" in done.stderr


def test_a_user_other_than_root_gets_sudo_lines(ubuntu: Machine) -> None:
    ubuntu.hide("node")

    done = ubuntu.install(STUB_UID="501")

    tools = missing_tools(done.stderr)
    assert tools[""] == ["sudo apt-get update"]
    assert tools[NODE][1] == "curl -fsSL https://deb.nodesource.com/setup_22.x | sudo bash -"
    assert all(line.startswith("sudo ") for line in (tools[NODE][0], tools[NODE][2]))


def test_a_mac_without_homebrew_is_told_to_install_it(macos: Machine) -> None:
    macos.hide("brew", "cmake")

    done = macos.install()

    assert_stopped(macos, done)
    assert "https://brew.sh" in done.stderr


def test_homebrews_python_is_found_when_the_one_on_path_does_not_run(macos: Machine) -> None:
    """As with a pyenv shim of a version that is not selected."""
    macos.program(macos.brew / "opt/python@3.12/bin/python3.12", PYTHON)
    macos.program(macos.path / "python3.12", "#!/bin/bash\nexit 127\n")

    done = macos.install()

    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("homebrews_rust", [False, True])
def test_homebrews_keg_only_rustup_is_found(macos: Machine, homebrews_rust: bool) -> None:
    """Also when Homebrew's own `rust` is on PATH, where the rustup lines alone change nothing."""
    macos.hide("rustup", *([] if homebrews_rust else ["cargo", "rustc"]))
    macos.program(macos.brew / "opt/rustup/bin/rustup", TOOL)

    done = macos.install(STUB_RUSTC="1.98.1", STUB_CARGO="1.98.1")

    assert done.returncode == 0, done.stdout + done.stderr
    macos.assert_built_with_the_pinned_rust()


@pytest.mark.parametrize(
    ("env", "release", "named"),
    [
        ({"STUB_OS": "Linux", "STUB_MACHINE": "aarch64"}, None, "Linux aarch64"),
        ({"STUB_OS": "Darwin", "STUB_MACHINE": "x86_64"}, None, "Darwin x86_64"),
        ({"STUB_OS": "MINGW64_NT", "STUB_MACHINE": "x86_64"}, None, "MINGW64_NT x86_64"),
        ({}, 'ID=ubuntu\nVERSION_ID="22.04"\n', "Linux ubuntu 22.04"),
        ({}, "ID=debian\nVERSION_ID=12\n", "Linux debian 12"),
        ({"NINELIVES_OS_RELEASE": "/no/such/file"}, None, "a Linux without /no/such/file"),
    ],
)
def test_an_unsupported_system_is_refused_by_name(
    ubuntu: Machine, env: dict[str, str], release: str | None, named: str
) -> None:
    if release:
        (ubuntu.root / "os-release").write_text(release)

    done = ubuntu.install(**env)

    assert done.returncode == 1
    assert f"{named} is not supported" in done.stderr
    assert "Windows is untested" in done.stderr
    assert not (ubuntu.repo / ".venv").exists()


def test_help_and_an_unknown_argument_change_nothing(ubuntu: Machine) -> None:
    assert "Usage: scripts/install.sh" in ubuntu.install("--help").stdout
    unknown = ubuntu.install("--force")

    assert unknown.returncode == 2
    assert "Usage: scripts/install.sh" in unknown.stderr
    assert not (ubuntu.repo / ".venv").exists()


@pytest.mark.parametrize(
    ("system", "lock"),
    [("macos", "requirements-dev-macos.lock"), ("ubuntu", "requirements-dev.lock")],
)
def test_it_installs_the_systems_lock_and_builds_into_this_checkout(
    tmp_path: Path, system: str, lock: str
) -> None:
    machine = Machine(tmp_path, system)

    done = machine.install(
        NINELIVES_VENV="/another/venv", NINELIVES_BUILD_DIR="/another/build", PYTHONPATH="/other"
    )

    assert done.returncode == 0, done.stdout + done.stderr
    repo = machine.repo.resolve()
    folders = f"{repo}/.venv {repo}/build {RUST}"
    pip = "pip -m pip --disable-pip-version-check install -q"
    assert machine.called() == [
        f"{pip} -r python/{lock}",
        f"{pip} --no-deps --no-build-isolation -e python",
        f"check.sh python-module {folders}",
        f"{pip} --no-deps --no-index --force-reinstall "
        "target/pymod/wheels/ninelives_sim-1-none-any.whl",
        f"check.sh cpp-build {folders}",
    ]


def test_a_second_run_reinstalls_neither_package(ubuntu: Machine) -> None:
    assert ubuntu.install().returncode == 0
    ubuntu.calls.unlink()

    done = ubuntu.install()

    assert done.returncode == 0, done.stdout + done.stderr
    assert not [call for call in ubuntu.called() if "-e python" in call or "--force" in call]


def test_a_rebuilt_rust_module_is_installed_again(ubuntu: Machine) -> None:
    assert ubuntu.install().returncode == 0
    ubuntu.calls.unlink()

    assert ubuntu.install(STUB_MODULE="two").returncode == 0

    assert [call for call in ubuntu.called() if "--force-reinstall" in call]
    assert (ubuntu.repo / ".venv/site/ninelives_sim/module.so").read_text() == "two\n"


@pytest.mark.parametrize("content", ["not a venv", "a venv of another Python"])
def test_a_venv_it_cannot_use_is_left_alone(ubuntu: Machine, content: str) -> None:
    kept = ubuntu.repo / ".venv" / "kept"
    kept.parent.mkdir()
    kept.write_text("work")
    if content == "a venv of another Python":
        (kept.parent / "pyvenv.cfg").write_text("home = elsewhere\n")
        ubuntu.program(kept.parent / "bin/python", "#!/bin/bash\nexit 1\n")

    done = ubuntu.install()

    assert done.returncode == 1
    assert "is not a Python 3.12 venv" in done.stderr
    assert kept.read_text() == "work"
    assert ubuntu.called() == []


def test_modules_that_cannot_be_imported_fail_the_run(ubuntu: Machine) -> None:
    done = ubuntu.install(STUB_IMPORT_FAILS="1")

    assert done.returncode == 1
    assert "cannot be imported" in done.stderr


def commands_of(job: str) -> str:
    return "\n".join(step.get("run", "") for step in WORKFLOW["jobs"][job]["steps"])


@pytest.mark.parametrize("job", INSTALL_JOBS)
def test_the_install_job_sets_up_with_nothing_but_the_script(job: str) -> None:
    uses = [step["uses"] for step in WORKFLOW["jobs"][job]["steps"] if "uses" in step]
    commands = commands_of(job)

    assert uses == ["actions/checkout@v4"]
    assert commands.count("scripts/install.sh") == 2
    assert "--episodes 20" in commands
    assert "--record all" in commands
    assert "ninelives.replay_recording" in commands
    assert "PYTHONPATH" not in str(WORKFLOW["jobs"][job])


def test_the_install_jobs_run_on_a_bare_ubuntu_and_a_mac() -> None:
    linux, mac = (WORKFLOW["jobs"][job] for job in INSTALL_JOBS)

    assert linux["container"] == "ubuntu:24.04"
    assert mac["runs-on"].startswith("macos-")


@pytest.mark.parametrize("job", INSTALL_JOBS)
def test_the_install_job_reads_the_lines_the_script_prints(ubuntu: Machine, job: str) -> None:
    ubuntu.hide("node", "make")
    output = ubuntu.install().stderr
    commands = commands_of(job)
    (expression,) = [line.split("'")[1] for line in commands.splitlines() if "sed -n" in line]
    (stopped,) = re.findall(r"grep -q '([^']+)'", commands)
    # Any other failure of the first run fails the job.
    assert stopped in output

    read = subprocess.run(
        ["sed", "-n", expression], input=output, capture_output=True, text=True, check=True
    ).stdout.splitlines()

    assert read == ["apt-get update", "apt-get install -y make", *NODESOURCE]


def pins(lock: str) -> dict[str, str]:
    text = (REPO / "python" / lock).read_text()
    return dict(re.findall(r"^([A-Za-z0-9_.-]+)==(\S+)$", text, re.MULTILINE))


def test_contributing_lists_every_difference_between_the_two_lock_files() -> None:
    linux = pins("requirements-dev.lock")
    macos = pins("requirements-dev-macos.lock")
    section = (REPO / "CONTRIBUTING.md").read_text().split("**Two lock files**")[1]
    # Table rows of a package, its macOS and Linux versions and the reason.
    rows = re.findall(
        r"^\| (\S+) \| (\d\S*) \| (\d\S*) \| [^|]+ \|$", section.split("\n## ")[0], re.MULTILINE
    )

    assert linux.keys() == macos.keys()
    differing = {name: (macos[name], linux[name]) for name in linux if linux[name] != macos[name]}
    assert {name: (on_macos, on_linux) for name, on_macos, on_linux in rows} == differing

#!/usr/bin/env bash
# Sets up this checkout: checks the system tools, makes .venv from this system's lock file and
# builds the two compiled modules. It installs no system tool; it prints the lines that do.
# A second run changes nothing. Written for bash 3.2 (macOS) as well as Ubuntu's.
set -euo pipefail

SUPPORTED="macOS arm64 with Homebrew, and Ubuntu 24.04 x86_64. Windows is untested."

usage() {
  cat <<EOF
Usage: scripts/install.sh
Checks the system tools, then makes .venv and builds the modules ninelives_sim and
ninelives_mujoco. A missing tool is named with the lines that install it.
Supported: $SUPPORTED
EOF
}

REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
VENV="$REPO/.venv"
# Set only by the tests, which stand in for other systems.
OS_RELEASE=${NINELIVES_OS_RELEASE:-/etc/os-release}
# pip would count a package on PYTHONPATH as installed and leave it out of .venv.
unset PYTHONPATH PYTHONHOME
# Either would build with another Rust than the pinned one.
unset RUSTC CARGO

die() {
  echo "install.sh: $*" >&2
  exit 1
}

# ---- The system --------------------------------------------------------------------------

unsupported() {
  die "$1 is not supported. Supported: $SUPPORTED"
}

# Sets SYSTEM and LOCK, or stops.
detect_system() {
  local machine release
  machine="$(uname -s) $(uname -m)"
  case $machine in
    "Darwin arm64")
      SYSTEM=macos
      LOCK=python/requirements-dev-macos.lock
      ;;
    "Linux x86_64")
      [ -r "$OS_RELEASE" ] || unsupported "a Linux without $OS_RELEASE"
      # shellcheck disable=SC1090
      release=$(. "$OS_RELEASE" && echo "${ID:-unknown} ${VERSION_ID:-unknown}")
      [ "$release" = "ubuntu 24.04" ] || unsupported "Linux $release"
      SYSTEM=ubuntu
      LOCK=python/requirements-dev.lock
      ;;
    *) unsupported "$machine" ;;
  esac
}

# Homebrew leaves some programs off PATH: rustup's cargo, and python@3.12 behind a pyenv shim.
find_homebrew() {
  BREW_PREFIX=""
  KEG_PYTHON=""
  if [ "$SYSTEM" != macos ] || ! command -v brew >/dev/null; then
    return 0
  fi
  BREW_PREFIX=$(brew --prefix)
  KEG_PYTHON="$BREW_PREFIX/opt/python@3.12/bin/python3.12"
  if ! command -v rustup >/dev/null && [ -d "$BREW_PREFIX/opt/rustup/bin" ]; then
    PATH="$BREW_PREFIX/opt/rustup/bin:$PATH"
  fi
}

# ---- The tools ---------------------------------------------------------------------------

MISSING=0
SUDO=""

# Names a missing tool with the lines that install it: missing NAME LINE...
# Each line to run is printed as "  run: LINE", which .github/workflows/ci.yml reads.
missing() {
  if [ "$MISSING" -eq 0 ]; then
    echo "install.sh: tools are missing. Run the lines after \"run:\", then scripts/install.sh again."
    if [ "$SYSTEM" = ubuntu ]; then
      echo "first, the package lists:"
      echo "  run: ${SUDO}apt-get update"
    fi
  fi
  MISSING=$((MISSING + 1))
  echo "missing: $1"
  shift
  local line
  for line in "$@"; do
    echo "  run: $line"
  done
}

# The line that installs a tool here: install_line "MACOS LINE" "APT PACKAGES".
install_line() {
  if [ "$SYSTEM" = macos ]; then
    echo "$1"
  else
    echo "${SUDO}apt-get install -y $2"
  fi
}

# Whether VERSION (x.y.z) is MAJOR.MINOR or newer: at_least VERSION MAJOR MINOR.
at_least() {
  [[ $1 =~ ^([0-9]+)\.([0-9]+) ]] || return 1
  local major=${BASH_REMATCH[1]} minor=${BASH_REMATCH[2]}
  [ "$major" -gt "$2" ] || { [ "$major" -eq "$2" ] && [ "$minor" -ge "$3" ]; }
}

# Whether the compiler finds a header. Without a compiler nothing counts as found.
has_header() {
  local include=""
  if [ -n "$BREW_PREFIX" ]; then
    include="-I$BREW_PREFIX/include"
  fi
  echo "#include <$1>" |
    c++ ${include:+"$include"} -std=c++20 -x c++ -E -o /dev/null - >/dev/null 2>&1
}

check_compiler() {
  c++ --version >/dev/null 2>&1 ||
    missing "a C++ compiler" "$(install_line "xcode-select --install" g++)"
  command -v make >/dev/null ||
    missing "make" "$(install_line "xcode-select --install" make)"
}

# Whether `rustc` or `cargo`, as found on PATH, is of the pinned version: is_pinned NAME.
is_pinned() {
  [ "$("$1" --version 2>/dev/null | cut -d ' ' -f 2)" = "$RUST_VERSION" ]
}

# The build runs the first cargo and rustc on PATH, and another Rust's (Homebrew's, say) ignore
# rustup. So the pinned toolchain's own folder goes first, and then the two are asked.
check_rust() {
  RUST_VERSION=$(sed -n 's/^channel = "\(.*\)"$/\1/p' rust-toolchain.toml)
  [ -n "$RUST_VERSION" ] || die "rust-toolchain.toml names no channel"
  # Without the flag rustup then updates itself, which Ubuntu's package cannot do: it exits 1
  # with the toolchain already installed.
  local toolchain="rustup toolchain install --no-self-update $RUST_VERSION" rustc
  if command -v rustup >/dev/null; then
    # Asked first: rustup may install a toolchain that it is only asked to run.
    if ! grep -q "^$RUST_VERSION-" <<<"$(rustup toolchain list)"; then
      missing "Rust $RUST_VERSION" "$toolchain"
      return 0
    fi
    rustc=$(rustup which --toolchain "$RUST_VERSION" rustc) ||
      die "rustup cannot find the rustc of Rust $RUST_VERSION; see above"
    PATH="${rustc%/*}:$PATH"
  fi
  if ! is_pinned rustc || ! is_pinned cargo; then
    missing "Rust $RUST_VERSION" \
      "$(install_line "brew install rustup" "ca-certificates rustup")" "$toolchain"
  fi
}

# Whether a program runs and is Python 3.12; a pyenv shim can exist and still not run.
is_python_3_12() {
  "$1" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))' >/dev/null 2>&1
}

# Sets PYTHON to the first Python 3.12 there is, or to nothing.
find_python() {
  local candidate
  PYTHON=""
  for candidate in python3.12 python3 "$KEG_PYTHON" "$VENV/bin/python"; do
    if is_python_3_12 "$candidate"; then
      PYTHON=$candidate
      return 0
    fi
  done
}

# 3.12 only: the locked numpy and scipy do not install on 3.11.
check_python() {
  find_python
  if [ -z "$PYTHON" ]; then
    missing "Python 3.12 (the lock files do not install on 3.11)" \
      "$(install_line "brew install python@3.12" "python3.12 python3.12-venv python3.12-dev")"
    return 0
  fi
  "$PYTHON" -c 'import ensurepip, venv; ensurepip.version()' >/dev/null 2>&1 ||
    missing "Python's venv module" \
      "$(install_line "brew install python@3.12" python3.12-venv)"
  "$PYTHON" -c 'import os, sys, sysconfig
sys.exit(not os.path.exists(os.path.join(sysconfig.get_path("include"), "Python.h")))' ||
    missing "Python's headers" "$(install_line "brew install python@3.12" python3.12-dev)"
}

check_cmake() {
  local version
  version=$(cmake --version 2>/dev/null) || version=""
  version=${version%%$'\n'*}
  at_least "${version##* }" 3 25 ||
    missing "CMake 3.25 or newer" "$(install_line "brew install cmake" "ca-certificates cmake")"
}

check_libraries() {
  { command -v protoc >/dev/null && has_header google/protobuf/descriptor.pb.h; } ||
    missing "protobuf (protoc and its headers)" \
      "$(install_line "brew install protobuf" "libprotobuf-dev protobuf-compiler")"
  has_header zstd.h ||
    missing "zstd (its headers)" "$(install_line "brew install zstd" libzstd-dev)"
}

# Ubuntu 24.04's own Node is too old, so its lines add NodeSource, as the Dockerfile does.
check_node() {
  local version
  version=$(node --version 2>/dev/null) || version=""
  if at_least "${version#v}" 22 18; then
    return 0
  fi
  local name="Node 22.18 or newer, for the game"
  if [ "$SYSTEM" = macos ]; then
    missing "$name" "brew install node"
  else
    missing "$name" \
      "${SUDO}apt-get install -y ca-certificates curl gnupg" \
      "curl -fsSL https://deb.nodesource.com/setup_22.x | ${SUDO}bash -" \
      "${SUDO}apt-get install -y nodejs"
  fi
}

check_tools() {
  if [ "$(id -u)" -ne 0 ]; then
    SUDO="sudo "
  fi
  check_compiler
  check_rust
  check_python
  check_cmake
  check_libraries
  check_node
  if [ "$MISSING" -eq 0 ]; then
    return 0
  fi
  if [ "$SYSTEM" = macos ] && [ -z "$BREW_PREFIX" ]; then
    echo "missing: Homebrew, which the brew lines need: install it from https://brew.sh"
  fi
  die "$MISSING missing; nothing was changed"
}

# ---- The venv and the modules ------------------------------------------------------------

# Never deletes a .venv: it may hold work.
check_venv() {
  if [ ! -e "$VENV" ] && [ ! -L "$VENV" ]; then
    return 0
  fi
  { [ -f "$VENV/pyvenv.cfg" ] && is_python_3_12 "$VENV/bin/python"; } ||
    die "$VENV is not a Python 3.12 venv. Move it away or delete it, then run this again."
}

venv_pip() {
  "$VENV/bin/python" -m pip --disable-pip-version-check "$@"
}

# Whether .venv imports `ninelives` from this checkout.
has_this_package() {
  "$VENV/bin/python" -I -c 'import pathlib, sys, ninelives
here = pathlib.Path(sys.argv[1]).resolve()
sys.exit(pathlib.Path(ninelives.__file__).resolve().parent != here)' \
    "$REPO/python/ninelives" >/dev/null 2>&1
}

install_packages() {
  # Also completes a venv whose making was interrupted before pip.
  if [ ! -x "$VENV/bin/pip" ]; then
    "$PYTHON" -m venv "$VENV"
  fi
  echo "-- packages of $LOCK (the first run downloads them)"
  venv_pip install -q -r "$LOCK"
  if ! has_this_package; then
    venv_pip install -q --no-deps --no-build-isolation -e python
  fi
}

# The build commands are check.sh's. The folders are named so that none of the caller's apply.
build_step() {
  NINELIVES_VENV="$VENV" NINELIVES_BUILD_DIR="$REPO/build" bash scripts/check.sh --step "$1"
}

# check.sh leaves the Rust module in target/pymod; .venv gets it only when it differs.
install_rust_module() {
  local site
  site=$("$VENV/bin/python" -I -c 'import sysconfig; print(sysconfig.get_path("platlib"))')
  if ! diff -rq -x __pycache__ target/pymod/mod/ninelives_sim "$site/ninelives_sim" \
    >/dev/null 2>&1; then
    venv_pip install -q --no-deps --no-index --force-reinstall \
      target/pymod/wheels/ninelives_sim-*.whl
  fi
}

build_modules() {
  # The pinned toolchain alone: rustup then fetches none of rust-toolchain.toml's extras.
  export RUSTUP_TOOLCHAIN=$RUST_VERSION
  echo "-- module ninelives_sim (Rust)"
  build_step python-module
  install_rust_module
  echo "-- module ninelives_mujoco (C++)"
  build_step cpp-build
}

check_imports() {
  "$VENV/bin/python" -I -c \
    'from ninelives.mujoco_batch import load_mujoco_module; load_mujoco_module()' ||
    die "the modules are built but cannot be imported; see above. In an iCloud-synced folder,\
 run: chflags nohidden .venv/lib/python3.12/site-packages/*.pth"
}

main() {
  case ${1:-} in
    "") ;;
    -h | --help)
      usage
      return 0
      ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
  detect_system
  find_homebrew
  check_tools >&2
  check_venv
  install_packages
  build_modules
  check_imports
  cat <<'EOF'
Done. Score 20 drops on MuJoCo and record them:
  .venv/bin/python -m ninelives.eval --controller pd --simulator mujoco --episodes 20 \
    --record all --record-dir runs/install/recordings --out runs/install
EOF
}

main "$@"

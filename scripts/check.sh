#!/usr/bin/env bash
# The checks GitHub runs, for this machine and for .github/workflows/ci.yml, and the table of
# which changes can break which check. CONTRIBUTING.md says how to add to either.
# Written for bash 3.2 (macOS) as well as Ubuntu's.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/check.sh                  run the parts a change since nightly can break
       scripts/check.sh --all            run every part
       scripts/check.sh --device         the quick checks for the files changed since nightly
       scripts/check.sh daily            run the two checks that GitHub runs once a day
       scripts/check.sh --step NAME      run one step
       scripts/check.sh --steps          list the step names
       scripts/check.sh --affected PATH  list the parts and jobs these files or folders can break
       scripts/check.sh --github-jobs    tell GitHub which jobs to run
       scripts/check.sh --tool-folder NAME  print where a pinned tool is kept
NINELIVES_VENV names the Python venv (default: .venv), NINELIVES_BUILD_DIR the folder for
C++ builds and logs (default: build), NINELIVES_TEST_SEED the C++ tests' seeded drops.
NINELIVES_SHARD=2/4 makes mujoco-pytest and web-e2e run the second quarter of their tests.
EOF
}

REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
SELF="scripts/check.sh"
VENV=${NINELIVES_VENV:-.venv}
case $VENV in
  /*) ;;
  *) VENV="$REPO/$VENV" ;;
esac
BUILD_DIR=${NINELIVES_BUILD_DIR:-build}
case $BUILD_DIR in
  /*) ;;
  *) BUILD_DIR="$REPO/$BUILD_DIR" ;;
esac
LOG_DIR="$BUILD_DIR/check"
MODULE_DIR="target/pymod"
PYTHON_PATH="$REPO/$MODULE_DIR/mod:$BUILD_DIR/cpp/python:$REPO/python"
LINUX_IMAGE="ninelives-cpp-linux"
SUMMARY_LIMIT=6000
DOCKER_WAIT_S=${NINELIVES_DOCKER_WAIT_S:-30}
TOOLS_DIR="$HOME/.cache/ninelives-tools"

PARTS="rust python web cpp"
JOBS="rust python mujoco web docker"
ALL_TARGETS="rust python web cpp mujoco docker"

die() {
  echo "check.sh: $*" >&2
  exit 2
}

# ---- Which paths can break which part or job -------------------------------------------

# Prints the parts and jobs a changed path can break. The first match wins, and a path that
# is not listed runs everything. Before narrowing a line, find every reader of the folder:
# tests, include_str!, imports and Dockerfile COPY lines. `docker` stands only on the lines of
# files that shape the images' build: what the images merely contain is covered once a day
# (daily.yml) and before main (github_jobs).
targets_for_path() {
  case $1 in
    crates/*/Cargo.toml) echo "rust python web mujoco docker" ;;
    crates/*) echo "rust python web mujoco" ;;
    configs/*) echo "rust python web cpp mujoco" ;;
    courses/* | models/*) echo "rust python web mujoco" ;;
    cpp/tests/data/*) echo "rust python cpp mujoco" ;;
    # The web pages read the car's size from its URDF, and the model's tests its original.
    assets/*) echo "python web cpp mujoco" ;;
    cpp/*) echo "python cpp mujoco" ;;
    python/* | sql/*) echo "python mujoco" ;;
    results/obstacle_hits_*) echo "rust python web mujoco" ;;
    results/*) echo "python web mujoco" ;;
    web/public/runs/* | web/public/checkpoints/* | web/bench/*) echo "python web mujoco" ;;
    web/package.json | web/package-lock.json | web/.npmrc | web/vite.config.ts | web/tsconfig*.json | \
      web/scripts/build-wasm.mjs | web/scripts/*-size.mjs) echo "web docker" ;;
    web/*) echo "web" ;;
    deploy/*Dockerfile) echo "python mujoco docker" ;;
    deploy/*) echo "docker" ;;
    docs/reported-car.md | docs/plans/tracked-runs.md | docs/training-setup.md) echo "python mujoco" ;;
    docs/ideas/*) echo "python mujoco" ;;
    docs/landing-examples.md | docs/images/landing-examples/*) echo "python mujoco" ;;
    docs/control-link.md) echo "rust" ;;
    docs/* | README.md | SPEC.md | CONTRIBUTING.md) echo "" ;;
    *) echo "$ALL_TARGETS" ;;
  esac
}

# The union of the targets of the given paths, one line, in the order of ALL_TARGETS.
targets_for_paths() {
  local found=" " path target result=""
  for path in "$@"; do
    found="$found$(targets_for_path "$path") "
  done
  for target in $ALL_TARGETS; do
    case $found in
      *" $target "*) result="$result $target" ;;
    esac
  done
  echo "${result# }"
}

# The words of $2 that are also words of $1.
only() {
  local word result=""
  for word in $2; do
    case " $1 " in
      *" $word "*) result="$result $word" ;;
    esac
  done
  echo "${result# }"
}

# The targets of everything that differs between a commit and the working tree, uncommitted
# and untracked files included. A move counts at both its old and its new path.
targets_since() {
  local list="$LOG_DIR/changed" path
  local paths
  paths=()
  mkdir -p "$LOG_DIR"
  git diff --name-only --no-renames -z "$1" >"$list" || die "git diff against $1 failed"
  git ls-files --others --exclude-standard -z >>"$list" || die "git ls-files failed"
  while IFS= read -r -d '' path; do
    paths[${#paths[@]}]=$path
  done <"$list"
  if [ ${#paths[@]} -eq 0 ]; then
    return 0
  fi
  targets_for_paths "${paths[@]}"
}

# The given paths one per line, with each folder replaced by the files in it: a folder can hold
# files that break more than the folder's own line of the table says.
expand_folders() {
  local path files
  for path in "$@"; do
    if [ ! -d "$path" ]; then
      echo "$path"
      continue
    fi
    files=$(git -c core.quotePath=false ls-files --cached --others --exclude-standard -- "$path") ||
      die "git ls-files $path failed"
    [ -n "$files" ] || die "no files in folder $path"
    echo "$files"
  done
}

print_affected() {
  local listed path targets
  local paths
  paths=()
  # Bash drops `set -e` inside a command substitution.
  listed=$(expand_folders "$@") || exit
  while IFS= read -r path; do
    paths[${#paths[@]}]=$path
  done <<<"$listed"
  targets=$(targets_for_paths "${paths[@]}")
  echo "parts: $(only "$PARTS" "$targets")"
  echo "jobs: $(only "$JOBS" "$targets")"
}

# ---- What GitHub compares with ----------------------------------------------------------

# A commit that passed CI and that this one builds on: the newest of nightwatch/test, where a
# commit is tested before nightly moves to it, else the newest of nightly. Empty if neither has one.
last_green_commit() {
  local branch commits commit
  for branch in nightwatch/test nightly; do
    commits=$(gh run list --workflow ci.yml --branch "$branch" --event push --status success \
      --limit 30 --json headSha --jq '.[].headSha') || continue
    for commit in $commits; do
      if git merge-base --is-ancestor "$commit" HEAD 2>/dev/null; then
        echo "$commit"
        return 0
      fi
    done
  done
}

# The commit this GitHub run is compared with. Empty means: run everything.
github_base() {
  case ${GITHUB_EVENT_NAME:-} in
    pull_request) git merge-base HEAD "origin/${GITHUB_BASE_REF:-}" 2>/dev/null || true ;;
    push)
      case ${GITHUB_REF:-} in
        refs/heads/nightly | refs/heads/nightwatch/test) last_green_commit ;;
      esac
      ;;
  esac
}

# Writes `<job>=true|false` for every job, to the log and to $GITHUB_OUTPUT.
github_jobs() {
  local base targets job answer
  base=$(github_base)
  if [ -n "$base" ]; then
    echo "comparing with $base"
    targets=$(targets_since "$base")
  else
    echo "nothing to compare with: every job runs"
    targets=$ALL_TARGETS
  fi
  # Railway deploys main, so nothing reaches it without the images being built.
  if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && [ "${GITHUB_BASE_REF:-}" = main ]; then
    targets="$targets docker"
  fi
  for job in $JOBS; do
    case " $targets " in
      *" $job "*) answer=true ;;
      *) answer=false ;;
    esac
    echo "$job=$answer"
    if [ -n "${GITHUB_OUTPUT:-}" ]; then
      echo "$job=$answer" >>"$GITHUB_OUTPUT"
    fi
  done
}

# ---- Pinned tools ------------------------------------------------------------------------

# Prints "VERSION SHA-256 URL" of a tool for this machine. CONTRIBUTING.md says how to update.
tool_release() {
  local machine platform
  machine="$(uname -s)-$(uname -m)"
  case $machine in
    Darwin-arm64) platform=macos ;;
    Linux-x86_64) platform=linux ;;
    *) die "no pinned tools for $machine; macOS arm64 and Linux x86_64 have them" ;;
  esac
  local gitleaks="https://github.com/gitleaks/gitleaks/releases/download/v8.30.1"
  local osv="https://github.com/google/osv-scanner/releases/download/v2.8.1"
  local pypi="https://files.pythonhosted.org/packages"
  case $1-$platform in
    gitleaks-macos)
      echo "8.30.1 b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5" \
        "$gitleaks/gitleaks_8.30.1_darwin_arm64.tar.gz" ;;
    gitleaks-linux)
      echo "8.30.1 551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb" \
        "$gitleaks/gitleaks_8.30.1_linux_x64.tar.gz" ;;
    osv-scanner-macos)
      echo "2.8.1 93c32a5854767fe0d99a5065ee082d9d9f62a20499b3dae2d0d7d21e62d84fe5" \
        "$osv/osv-scanner_darwin_arm64" ;;
    osv-scanner-linux)
      echo "2.8.1 57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f" \
        "$osv/osv-scanner_linux_amd64" ;;
    basedpyright-*)
      echo "1.40.3 ead5357f9b30f372479ef0f281d2cd386275a109d14f3ed1bfafff37dd5ed718" \
        "$pypi/95/53/2dcb03b2e94448588a1df2c37538426b543478c195d9a6e5814bd03375da/basedpyright-1.40.3-py3-none-any.whl" ;;
    node-macos)
      echo "24.19.0 e12cbfd69089504e42fb14194ce734a9dcf3eb38c820ca63dd511d36fb964e9c" \
        "$pypi/8c/52/0774b52c7be8151ad9d5aff44edc100c3f13d6d8eb3765f63ffa40e69fe8/nodejs_wheel_binaries-24.19.0-py2.py3-none-macosx_13_0_arm64.whl" ;;
    node-linux)
      echo "24.19.0 4196a947bcc883f2003ab101762d729f3e99b5e86b75bd09151563403e2eceb8" \
        "$pypi/f4/89/6631d0982353da1bb7bc00bb1988f702822c62b42634f57999ee53b5c337/nodejs_wheel_binaries-24.19.0-py2.py3-none-manylinux_2_28_x86_64.whl" ;;
    *) die "unknown tool '$1'" ;;
  esac
}

# The folder a tool is kept in. It names the checksum, so a new pin is never met by an old copy.
tool_folder() {
  local release version sha url
  release=$(tool_release "$1") || exit
  read -r version sha url <<<"$release"
  echo "$TOOLS_DIR/$1-$version-${sha:0:12}"
}

# Unpacks a checked download into a folder.
unpack_tool() {
  local tool=$1 download=$2 folder=$3
  mkdir "$folder"
  case $download in
    *.tar.gz) tar -xzf "$download" -C "$folder" ;;
    *.whl)
      require_venv
      "$VENV/bin/pip" install -q --disable-pip-version-check --no-deps --no-index \
        --target "$folder" "$download"
      ;;
    *)
      cp "$download" "$folder/$tool"
      chmod +x "$folder/$tool"
      ;;
  esac
}

# Fetches a pinned tool for a step, unless it is there, and sets TOOL_DIR to its folder.
# A failed download ends the step: NOT RUN on this machine, a failure on GitHub.
install_tool() {
  local tool=$1 step=$2 release version sha url download staged actual
  TOOL_DIR=$(tool_folder "$tool") || exit
  if [ -d "$TOOL_DIR" ]; then
    return 0
  fi
  release=$(tool_release "$tool") || exit
  read -r version sha url <<<"$release"
  mkdir -p "$TOOLS_DIR" "$LOG_DIR"
  FETCH_DIR=$(mktemp -d "$TOOLS_DIR/.fetch.XXXXXX")
  trap 'rm -rf "$FETCH_DIR"' EXIT
  download="$FETCH_DIR/${url##*/}"
  if ! curl -fsSL --retry 2 --connect-timeout 20 --max-time 600 -o "$download" "$url"; then
    [ -z "${GITHUB_ACTIONS:-}" ] || die "could not download $url"
    echo "NOT RUN $step: could not download $url" | tee "$LOG_DIR/$step.notrun"
    exit 0
  fi
  actual=$(shasum -a 256 "$download" | cut -d ' ' -f 1)
  [ "$actual" = "$sha" ] ||
    die "wrong checksum for $url: expected $sha, got $actual. Nothing was kept."
  # Parts and worktrees can fetch at once. The folder appears whole, by one rename; a run that
  # loses the race leaves a spare copy inside the winner's folder, which does no harm.
  staged="$FETCH_DIR/unpacked"
  unpack_tool "$tool" "$download" "$staged"
  mv "$staged" "$TOOL_DIR" 2>/dev/null || [ -d "$TOOL_DIR" ] || die "cannot create $TOOL_DIR"
  rm -rf "$FETCH_DIR"
  trap - EXIT
}

# ---- The steps ---------------------------------------------------------------------------

step_names() {
  cat <<'EOF'
secrets
rust-format
rust-clippy
rust-no-rapier
rust-test
rust-test-control
rust-test-rest
rust-speed-sweep
python-module
python-ruff
python-types
python-pytest
mujoco-pytest
flight-check
cpp-build
cpp-test
cpp-sanitize
cpp-tsan
cpp-linux
cpp-memory
holes
web-lint
web-wasm
web-wasm-e2e
web-test-wasm
web-build
web-e2e
web-wasm-size
web-install
web-types
device-rust-test
device-pytest
EOF
}

# The commit the working tree is compared with on this machine. Empty if there is none.
local_base() {
  git merge-base HEAD nightly 2>/dev/null || git merge-base HEAD origin/nightly 2>/dev/null || true
}

# A commit of the index, and on it a commit of the working tree with its untracked files, so one
# scan of commits also covers what is not committed. Both go into a throwaway index and object
# folder in $1: the repository's own are only read. Prints the second commit.
# Its caller captures that, and bash drops `set -e` there, so every git call checks itself.
snapshot_commit() {
  local scratch=$1 index staged tree warnings
  local failed="could not take a copy of the change, so it was not scanned; see above"
  index=$(git rev-parse --git-path index) || die "$failed"
  if [ -f "$index" ]; then
    # Git trusts file times against the index time.
    cp -p "$index" "$scratch/index" || die "$failed"
  fi
  export GIT_INDEX_FILE="$scratch/index"
  export GIT_AUTHOR_NAME=check GIT_AUTHOR_EMAIL=check@localhost
  export GIT_COMMITTER_NAME=check GIT_COMMITTER_EMAIL=check@localhost
  tree=$(git write-tree) || die "$failed"
  staged=$(git commit-tree "$tree" -p HEAD -m staged) || die "$failed"
  # Git only warns about a folder it cannot open, and leaves its files out.
  warnings=$(LC_ALL=C git add -A 2>&1) || die "$warnings"$'\n'"$failed"
  echo "$warnings" >&2
  case $warnings in
    *"could not open directory"*) die "$failed" ;;
  esac
  tree=$(git write-tree) || die "$failed"
  git commit-tree "$tree" -p "$staged" -m uncommitted || die "$failed"
}

# Scans the change for keys and passwords: its commits, and what is staged, changed or
# untracked. Without a commit to compare with, the whole history of HEAD is scanned.
step_secrets() {
  local base snapshot range objects output status=0
  if [ -n "${GITHUB_EVENT_NAME:-}" ]; then
    base=$(github_base)
  else
    base=$(local_base)
  fi
  install_tool gitleaks secrets
  objects=$(cd "$(git rev-parse --git-path objects)" && pwd)
  SCRATCH_DIR=$(mktemp -d)
  trap 'rm -rf "$SCRATCH_DIR"' EXIT
  mkdir "$SCRATCH_DIR/objects"
  export GIT_OBJECT_DIRECTORY="$SCRATCH_DIR/objects" GIT_ALTERNATE_OBJECT_DIRECTORIES="$objects"
  # In a subshell, so that the throwaway index stays out of this one.
  snapshot=$(snapshot_commit "$SCRATCH_DIR")
  range="${base:+$base..}$snapshot"
  echo "scanning $range"
  # A merge shows no diff by default, which would hide a key added while resolving a conflict.
  output=$("$TOOL_DIR/gitleaks" git --redact --verbose --no-banner --no-color \
    --log-opts="--diff-merges=first-parent $range" . 2>&1) || status=$?
  echo "$output"
  [ "$status" -eq 0 ] || exit "$status"
  # gitleaks reports no leaks and succeeds when the `git log` it reads from failed.
  if grep -q ' ERR ' <<<"$output"; then
    die "gitleaks could not read the change, so it was not scanned; see above"
  fi
}

require_venv() {
  [ -x "$VENV/bin/python" ] ||
    die "no Python venv at $VENV: create it (CONTRIBUTING.md) or set NINELIVES_VENV"
}

require_web() {
  local version major rest
  version=$(node --version 2>/dev/null) || die "node is not on PATH; web/ needs 22.18 or newer"
  version=${version#v}
  major=${version%%.*}
  rest=${version#*.}
  if [ "$major" -lt 22 ] || { [ "$major" -eq 22 ] && [ "${rest%%.*}" -lt 18 ]; }; then
    die "node $version is too old; web/ needs 22.18 or newer"
  fi
  local installed="web/node_modules/.package-lock.json"
  if [ ! -f "$installed" ] || [ web/package-lock.json -nt "$installed" ]; then
    die "web/node_modules is missing or older than the lockfile: run \`cd web && npm ci\`"
  fi
}

cpu_count() {
  getconf _NPROCESSORS_ONLN
}

step_rust_format() {
  cargo fmt --all -- --check
}

step_rust_clippy() {
  cargo clippy --workspace --all-targets --locked -- -D warnings
}

# The crates that build without the old physics engine, so that removing it stays a deletion
# (docs/adr/006-rules-without-a-physics-engine.md). Every target and feature counts.
step_rust_no_rapier() {
  local crate tree
  for crate in nl-rules nl-control nl-policy; do
    tree=$(cargo tree -p "$crate" -e normal --target all --all-features --locked) ||
      die "cargo tree failed for $crate; see above"
    if grep -q rapier3d <<<"$tree"; then
      echo "$tree"
      die "$crate depends on rapier3d, which it must not; the tree above shows through what"
    fi
  done
}

step_rust_test() {
  cargo test --workspace --locked
}

# The same tests in two halves, for two jobs: nl-control's take longer than all the others.
step_rust_test_control() {
  cargo test -p nl-control --locked
}

step_rust_test_rest() {
  cargo test --workspace --exclude nl-control --locked
}

# A clean entry on any covered piece up to 200 km/h never crashes (docs/contracts/survival.md).
# 768 runs, release build: a regression in the physics, the pieces or the crash rules shows up
# here as crashed > 0.
step_rust_speed_sweep() {
  cargo run --release --locked -q -p nl-control --example speed_sweep -- --seeds 1 --out target/sweep_ci
  python3 -c "import json; t = json.load(open('target/sweep_ci.json'))['totals']; print(t); assert t['runs'] == 768 and t['crashed'] == 0, t"
}

# Release: the env tests run hundreds of physics steps, far too slow unoptimised. The module
# goes into target/, never into the venv, which other checkouts may share.
step_python_module() {
  require_venv
  rm -rf "$MODULE_DIR"
  "$VENV/bin/maturin" build --release -q -i "$VENV/bin/python" -m crates/nl-py/Cargo.toml \
    -o "$MODULE_DIR/wheels"
  "$VENV/bin/pip" install -q --disable-pip-version-check --no-deps --no-index \
    --target "$MODULE_DIR/mod" "$MODULE_DIR"/wheels/ninelives_sim-*.whl
}

step_python_ruff() {
  require_venv
  "$VENV/bin/ruff" check python
  "$VENV/bin/ruff" format --check python
}

# Types of python/ninelives (python/pyproject.toml). Errors in python/.basedpyright/baseline.json
# pass, new ones fail, and no run rewrites that file. The Node is pinned too, so the machine's
# does not matter.
step_python_types() {
  require_venv
  local node
  install_tool node python-types
  node="$TOOL_DIR/nodejs_wheel/bin/node"
  install_tool basedpyright python-types
  "$node" "$TOOL_DIR/basedpyright/index.js" --project python --pythonpath "$VENV/bin/python" \
    --baselinemode=discard
}

# Without the C++ module the tests that need it skip.
step_python_pytest() {
  require_venv
  PYTHONPATH="$PYTHON_PATH" "$VENV/bin/pytest" python/tests
}

# The same tests, where a missing module fails instead of skipping. With NINELIVES_SHARD, only
# that shard's files.
step_mujoco_pytest() {
  require_venv
  local files=python/tests
  if [ -n "${NINELIVES_SHARD:-}" ]; then
    files=$("$VENV/bin/python" python/tests/shards.py "$NINELIVES_SHARD")
    [ -n "$files" ] || die "shard $NINELIVES_SHARD has no test files"
    echo "$files"
  fi
  # shellcheck disable=SC2086
  NINELIVES_REQUIRE_MODULES=1 PYTHONPATH="$PYTHON_PATH" "$VENV/bin/pytest" $files
}

step_flight_check() {
  require_venv
  PYTHONPATH="$PYTHON_PATH" "$VENV/bin/python" -m ninelives.flight_check \
    --out "$BUILD_DIR/flight_check/linux.json"
}

# Configures and builds one C++ tree: cpp_tree FOLDER [CMAKE ARGUMENTS].
cpp_tree() {
  local folder=$1
  shift
  require_venv
  cmake -S cpp -B "$folder" -DPython_EXECUTABLE="$VENV/bin/python" "$@"
  cmake --build "$folder" -j "$(cpu_count)"
}

step_cpp_build() {
  cpp_tree "$BUILD_DIR/cpp"
}

step_cpp_test() {
  ctest --test-dir "$BUILD_DIR/cpp" --output-on-failure
}

step_cpp_sanitize() {
  cpp_tree "$BUILD_DIR/cpp-sanitize" -DNINELIVES_SANITIZE=ON -DNINELIVES_PYTHON=OFF \
    -DCMAKE_BUILD_TYPE=Debug
  ctest --test-dir "$BUILD_DIR/cpp-sanitize" --output-on-failure
}

step_cpp_tsan() {
  cpp_tree "$BUILD_DIR/cpp-tsan" -DNINELIVES_TSAN=ON -DNINELIVES_PYTHON=OFF \
    -DCMAKE_BUILD_TYPE=RelWithDebInfo
  ctest --test-dir "$BUILD_DIR/cpp-tsan" --output-on-failure
}

# The seed of the day's C++ tests: today's date in UTC, unless one is given.
daily_seed() {
  echo "${NINELIVES_TEST_SEED:-$(date -u +%Y%m%d)}"
}

# The sanitizer tests with other violent drops each day (cpp/tests/test_batch.cpp), to reach
# memory errors that a fixed set of drops never does.
step_cpp_memory() {
  local seed
  seed=$(daily_seed)
  echo "NINELIVES_TEST_SEED=$seed; repeat: NINELIVES_TEST_SEED=$seed $SELF --step cpp-sanitize"
  NINELIVES_TEST_SEED=$seed step_cpp_sanitize
}

# Known holes in the locked packages. osv-scanner.toml lists what is ignored, until when and why.
step_holes() {
  local output status=0
  install_tool osv-scanner holes
  output=$("$TOOL_DIR/osv-scanner" scan source --config osv-scanner.toml --no-resolve \
    -L Cargo.lock -L requirements.txt:python/requirements-dev.lock \
    -L web/package-lock.json 2>&1) || status=$?
  echo "$output"
  [ "$status" -eq 0 ] || exit "$status"
  # The scanner passes a file it can read no package from, if it can read the others.
  if grep -q 'file and found 0 packages' <<<"$output"; then
    die "a lock file holds no packages that can be scanned; see above"
  fi
}

# Whether the Docker daemon answers within DOCKER_WAIT_S; a hung one would otherwise hang the
# run. macOS has no `timeout`.
docker_answers() {
  docker info >/dev/null 2>&1 &
  local pid=$! waited=0
  while kill -0 "$pid" 2>/dev/null; do
    if [ "$waited" -ge "$DOCKER_WAIT_S" ]; then
      kill "$pid"
      return 1
    fi
    sleep 1
    waited=$((waited + 1))
  done
  wait "$pid"
}

# The C++ tests, plain and sanitized, with GCC in GitHub's Ubuntu (cpp/linux.Dockerfile).
# The source is mounted read-only and each container builds from nothing, as GitHub does, so
# no checkout can reuse another's objects and this machine's build/ is never touched.
step_cpp_linux() {
  if ! docker_answers; then
    echo "NOT RUN cpp-linux (C++ with GCC): Docker does not answer. Start it with \`colima start\`." \
      >"$LOG_DIR/cpp-linux.notrun"
    return 0
  fi
  docker build -t "$LINUX_IMAGE" -f cpp/linux.Dockerfile cpp
  docker run --rm -v "$REPO:/repo:ro" "$LINUX_IMAGE"
}

step_web_lint() {
  require_web
  (cd web && npm run lint)
}

step_web_wasm() {
  require_web
  (cd web && npm run wasm)
}

# For the browser tests: optimised, so that pages start sooner, with the debug build's checks.
step_web_wasm_e2e() {
  require_web
  (cd web && npm run wasm:e2e)
}

step_web_test_wasm() {
  require_web
  (cd web && npm run test:wasm)
}

step_web_build() {
  require_web
  (cd web && npm run build)
}

# With NINELIVES_SHARD, only that shard's tests.
step_web_e2e() {
  require_web
  if [ -n "${NINELIVES_SHARD:-}" ]; then
    (cd web && node scripts/e2e-shard.mjs "$NINELIVES_SHARD")
  else
    (cd web && npm run test:e2e)
  fi
}

# SPEC 11.7: the release wasm is at most 2.5 MB gzipped.
step_web_wasm_size() {
  require_web
  (cd web && npm run wasm:release && npm run build && npm run size)
}

# ---- The steps that only --device runs ----------------------------------------------------

# The files that differ from nightly, one per line, uncommitted and untracked ones included.
# Without a nightly to compare with, every file.
device_changes() {
  local base
  base=$(local_base)
  if [ -z "$base" ]; then
    git -c core.quotePath=false ls-files --cached --others --exclude-standard ||
      die "git ls-files failed"
    return 0
  fi
  git -c core.quotePath=false diff --name-only --no-renames "$base" || die "git diff failed"
  git -c core.quotePath=false ls-files --others --exclude-standard || die "git ls-files failed"
}

# The crates with a changed file that are still there, one per line.
device_crates() {
  local changed path crate
  # Bash drops `set -e` inside a command substitution, where this function runs.
  changed=$(device_changes) || exit
  while IFS= read -r path; do
    case $path in
      crates/*/*)
        crate=${path#crates/}
        crate=${crate%%/*}
        if [ -f "crates/$crate/Cargo.toml" ]; then
          echo "$crate"
        fi
        ;;
    esac
  done <<<"$changed" | sort -u
}

# The changed test files, and test_<module>.py of each changed module, one per line.
device_test_files() {
  local changed path file
  changed=$(device_changes) || exit
  while IFS= read -r path; do
    case $path in
      python/tests/test_*.py) file=$path ;;
      python/ninelives/*.py) file=python/tests/test_${path##*/} ;;
      *) continue ;;
    esac
    if [ -f "$file" ]; then
      echo "$file"
    fi
  done <<<"$changed" | sort -u
}

step_web_install() {
  local installed="web/node_modules/.package-lock.json"
  if [ ! -f "$installed" ] || [ web/package-lock.json -nt "$installed" ]; then
    (cd web && npm ci --no-audit --no-fund)
  fi
}

# The type checks of `npm run build`, without the build.
step_web_types() {
  require_web
  (cd web && npm exec --no -- tsc -p tsconfig.json && npm exec --no -- tsc -p tsconfig.node.json)
}

step_device_rust_test() {
  local crates crate
  crates=$(device_crates) || exit
  for crate in $crates; do
    cargo test -p "$crate" --locked
  done
}

step_device_pytest() {
  require_venv
  local files
  files=$(device_test_files) || exit
  if [ -z "$files" ]; then
    echo "No changed test file or module with tests."
    return 0
  fi
  echo "$files"
  # shellcheck disable=SC2086
  NINELIVES_REQUIRE_MODULES=1 PYTHONPATH="$PYTHON_PATH" "$VENV/bin/pytest" $files
}

# Runs one step in a shell of its own, so that `set -e` holds inside it.
run_step() {
  grep -qx -- "$1" <<<"$(step_names)" || die "unknown step '$1'; see $SELF --steps"
  "step_$(echo "$1" | tr '-' '_')"
}

# ---- A local run -------------------------------------------------------------------------

# Runs a step into its log and records a failure. Steps named after `--after` must have passed
# first: logged_step NAME [--after "NAME NAME"].
logged_step() {
  local name=$1 needed
  for needed in ${3:-}; do
    if [ ! -e "$LOG_DIR/$needed.ok" ]; then
      echo "$name (needs $needed)" >>"$LOG_DIR/skipped"
      return 0
    fi
  done
  echo "-- $name"
  local started=$SECONDS
  # A new shell, not a function call: inside `if` or `||`, bash ignores `set -e`.
  if bash "$SELF" --step "$name" >"$LOG_DIR/$name.log" 2>&1; then
    if [ -e "$LOG_DIR/$name.notrun" ]; then
      echo "   $name NOT RUN"
      return 0
    fi
    touch "$LOG_DIR/$name.ok"
    echo "   $name passed in $((SECONDS - started)) s"
  else
    echo "$name ${3:-}" >>"$LOG_DIR/failed"
    echo "   $name FAILED after $((SECONDS - started)) s"
  fi
}

run_part() {
  case $1 in
    rust)
      logged_step rust-format
      logged_step rust-clippy
      logged_step rust-no-rapier
      logged_step rust-test
      ;;
    python)
      logged_step python-ruff
      logged_step python-types
      logged_step python-module
      logged_step mujoco-pytest --after "cpp-build python-module"
      ;;
    web)
      logged_step web-lint
      logged_step web-wasm
      logged_step web-test-wasm --after web-wasm
      logged_step web-build --after web-wasm
      ;;
    cpp)
      logged_step cpp-test --after cpp-build
      logged_step cpp-sanitize
      logged_step cpp-linux
      ;;
    *) die "unknown part '$1'" ;;
  esac
}

# The last lines of a log, at most $2 bytes.
log_tail() {
  tail -n 25 "$1" | tail -c "$2"
}

# Everything after the steps have run, with a note on what the run left out. The whole of it
# stays within SUMMARY_LIMIT.
summary() {
  local note=$1 ending name needed step command repeat count=0 room
  ending=$(
    cat "$LOG_DIR"/*.notrun 2>/dev/null || true
    if [ -s "$LOG_DIR/skipped" ]; then
      echo "Not run after a failure: $(tr '\n' ';' <"$LOG_DIR/skipped")"
    fi
    echo "$note"
  )
  if [ ! -s "$LOG_DIR/failed" ]; then
    printf '%s\nAll steps that ran passed.\n' "$ending"
    return 0
  fi
  repeat="$SELF --step"
  if [ -n "${NINELIVES_VENV:-}" ]; then
    repeat="NINELIVES_VENV=$NINELIVES_VENV $repeat"
  fi
  if [ -n "${NINELIVES_TEST_SEED:-}" ]; then
    repeat="NINELIVES_TEST_SEED=$NINELIVES_TEST_SEED $repeat"
  fi
  count=$(wc -l <"$LOG_DIR/failed")
  # Each failure gets an equal share of what the fixed lines leave, less its own headings.
  room=$(((SUMMARY_LIMIT - ${#ending} - 200) / count - 4 * ${#repeat} - 160))
  if [ "$room" -lt 0 ]; then
    room=0
  fi
  while read -r name needed; do
    # What the step needs is run again first, so that it does not test an old build.
    command=""
    for step in $needed $name; do
      command="$command${command:+ && }$repeat $step"
    done
    # `--step secrets` passes when nothing could be scanned, so it cannot repeat this failure.
    if [ "$name" = secrets ] && [ -e "$LOG_DIR/secrets.unscanned" ]; then
      command="${repeat%--step}--device"
    fi
    printf 'FAILED %s\n  repeat: %s\n' "$name" "$command"
    log_tail "$LOG_DIR/$name.log" "$room"
    echo
  done <"$LOG_DIR/failed"
  printf '%s\n%s step(s) failed. Full logs: %s/\n' "$ending" $((count)) "$LOG_DIR"
  return 1
}

start_logs() {
  rm -rf "$LOG_DIR"
  mkdir -p "$LOG_DIR"
}

# Scans for secrets, then runs the given parts, two at once at most.
run_parts() {
  local parts=$1
  start_logs
  logged_step secrets
  # The python and cpp parts share build/cpp, so it is built once, before either starts.
  case " $parts " in
    *" python "* | *" cpp "*) logged_step cpp-build ;;
  esac
  # A part records its own failures; a status from xargs means a part itself broke.
  # shellcheck disable=SC2086
  if [ -n "$parts" ] && ! printf '%s\n' $parts | xargs -n 1 -P 2 bash "$SELF" --part; then
    die "a part stopped early; see the lines above"
  fi
  summary "Left to GitHub: browser tests (web-e2e), wasm size (web-wasm-size), TSan (cpp-tsan),\
 flight check (flight-check), speed sweep (rust-speed-sweep) and the Docker images."
}

# The quick checks for this machine before a change goes to GitHub, chosen by the files changed
# and run one after the other. The change becomes public when it is pushed, so here a secrets
# scan that could not run is a failure.
run_device() {
  local changed path crates tests rust="" python="" web=""
  start_logs
  changed=$(device_changes) || exit
  while IFS= read -r path; do
    case $path in
      crates/* | *.rs | Cargo.toml | Cargo.lock | clippy.toml | rust-toolchain.toml) rust=yes ;;
      python/*) python=yes ;;
      web/*) web=yes ;;
    esac
  done <<<"$changed"

  logged_step secrets
  if [ -e "$LOG_DIR/secrets.notrun" ]; then
    mv "$LOG_DIR/secrets.notrun" "$LOG_DIR/secrets.log"
    echo secrets >>"$LOG_DIR/failed"
    touch "$LOG_DIR/secrets.unscanned"
    echo "   secrets FAILED: nothing was scanned"
  fi
  if [ -n "$rust" ]; then
    logged_step rust-format
    logged_step rust-clippy
    crates=$(device_crates) || exit
    if [ -n "$crates" ]; then
      logged_step device-rust-test
    fi
  fi
  if [ -n "$python" ]; then
    logged_step python-ruff
    logged_step python-types
    tests=$(device_test_files) || exit
    if [ -n "$tests" ]; then
      logged_step python-module
      logged_step cpp-build
      logged_step device-pytest --after "cpp-build python-module"
    fi
  fi
  if [ -n "$web" ]; then
    logged_step web-install
    logged_step web-lint --after web-install
    # The types of the wasm module are generated, and the sources import them.
    logged_step web-wasm --after web-install
    logged_step web-types --after web-wasm
  fi
  summary "Left to GitHub: every check that --device did not list above."
}

# The checks of .github/workflows/daily.yml, one after the other.
run_daily() {
  NINELIVES_TEST_SEED=$(daily_seed)
  export NINELIVES_TEST_SEED
  start_logs
  logged_step holes
  logged_step cpp-memory
  summary ""
}

changed_parts() {
  local base targets
  base=$(local_base)
  if [ -z "$base" ]; then
    echo "No nightly branch to compare with: running every part." >&2
    echo "$PARTS"
    return 0
  fi
  echo "Comparing with $base (merge base with nightly)." >&2
  # Bash drops `set -e` inside a command substitution, where this function runs.
  targets=$(targets_since "$base") || exit
  only "$PARTS" "$targets"
}

main() {
  case ${1:-} in
    "")
      local parts
      parts=$(changed_parts)
      if [ -z "$parts" ]; then
        echo "Nothing changed that a local part checks. Use --all to run every part."
      else
        echo "Parts: $parts"
      fi
      run_parts "$parts"
      ;;
    --all) run_parts "$PARTS" ;;
    --device) run_device ;;
    daily) run_daily ;;
    --step)
      [ $# -eq 2 ] || die "--step takes one step name"
      mkdir -p "$LOG_DIR"
      rm -f "$LOG_DIR/$2.notrun"
      run_step "$2"
      cat "$LOG_DIR/$2.notrun" 2>/dev/null || true
      ;;
    --part)
      [ $# -eq 2 ] || die "--part takes one part name"
      run_part "$2"
      ;;
    --steps) step_names ;;
    --affected)
      shift
      [ $# -gt 0 ] || die "--affected takes at least one path"
      print_affected "$@"
      ;;
    --github-jobs) github_jobs ;;
    --tool-folder)
      [ $# -eq 2 ] || die "--tool-folder takes one tool name"
      tool_folder "$2"
      ;;
    -h | --help) usage ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
}

main "$@"

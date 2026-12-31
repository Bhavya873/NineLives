#!/usr/bin/env bash
# The checks GitHub runs, for this machine and for .github/workflows/ci.yml, and the table of
# which changes can break which check. CONTRIBUTING.md says how to add to either.
# Written for bash 3.2 (macOS) as well as Ubuntu's.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/check.sh                  run the parts a change since nightly can break
       scripts/check.sh --all            run every part
       scripts/check.sh --step NAME      run one step
       scripts/check.sh --steps          list the step names
       scripts/check.sh --affected PATH  list the parts and jobs these files or folders can break
       scripts/check.sh --github-jobs    tell GitHub which jobs to run
NINELIVES_VENV names the Python venv (default: .venv), NINELIVES_BUILD_DIR the folder for
C++ builds and logs (default: build).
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
# tests, include_str!, imports and Dockerfile COPY lines.
targets_for_path() {
  case $1 in
    crates/*) echo "rust python web mujoco docker" ;;
    configs/*) echo "rust python web cpp mujoco docker" ;;
    courses/* | models/*) echo "rust python web mujoco docker" ;;
    cpp/tests/data/*) echo "rust python cpp mujoco" ;;
    cpp/* | assets/*) echo "python cpp mujoco" ;;
    python/* | sql/*) echo "python mujoco" ;;
    results/*) echo "python web mujoco" ;;
    web/public/runs/* | web/public/checkpoints/* | web/bench/*) echo "python web mujoco docker" ;;
    web/*) echo "web docker" ;;
    deploy/*Dockerfile) echo "python mujoco docker" ;;
    deploy/*) echo "docker" ;;
    docs/reported-car.md | docs/plans/tracked-runs.md | docs/training-setup.md) echo "python mujoco" ;;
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

# The newest commit of nightly that passed CI and that this one builds on. Empty if none.
last_green_commit() {
  local commits commit
  commits=$(gh run list --workflow ci.yml --branch nightly --event push --status success \
    --limit 30 --json headSha --jq '.[].headSha') || return 0
  for commit in $commits; do
    if git merge-base --is-ancestor "$commit" HEAD 2>/dev/null; then
      echo "$commit"
      return 0
    fi
  done
}

# The commit this GitHub run is compared with. Empty means: run everything.
github_base() {
  case ${GITHUB_EVENT_NAME:-} in
    pull_request) git merge-base HEAD "origin/${GITHUB_BASE_REF:-}" 2>/dev/null || true ;;
    push)
      if [ "${GITHUB_REF:-}" = refs/heads/nightly ]; then
        last_green_commit
      fi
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

# ---- The steps ---------------------------------------------------------------------------

step_names() {
  cat <<'EOF'
rust-format
rust-clippy
rust-test
rust-speed-sweep
python-module
python-ruff
python-pytest
mujoco-pytest
flight-check
cpp-build
cpp-test
cpp-sanitize
cpp-tsan
cpp-linux
web-lint
web-wasm
web-test-wasm
web-build
web-e2e
web-wasm-size
EOF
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

step_rust_test() {
  cargo test --workspace --locked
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

# Without the C++ module the tests that need it skip.
step_python_pytest() {
  require_venv
  PYTHONPATH="$PYTHON_PATH" "$VENV/bin/pytest" python/tests
}

# The same tests, where a missing module fails instead of skipping.
step_mujoco_pytest() {
  require_venv
  NINELIVES_REQUIRE_MODULES=1 PYTHONPATH="$PYTHON_PATH" "$VENV/bin/pytest" python/tests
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

step_web_test_wasm() {
  require_web
  (cd web && npm run test:wasm)
}

step_web_build() {
  require_web
  (cd web && npm run build)
}

step_web_e2e() {
  require_web
  (cd web && npm run test:e2e)
}

# SPEC 11.7: the release wasm is at most 2.5 MB gzipped.
step_web_wasm_size() {
  require_web
  (cd web && npm run wasm:release && npm run build && npm run size)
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
      logged_step rust-test
      ;;
    python)
      logged_step python-ruff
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

# Everything after the steps have run. The whole of it stays within SUMMARY_LIMIT.
summary() {
  local ending name needed step command repeat count=0 room
  ending=$(
    cat "$LOG_DIR"/*.notrun 2>/dev/null || true
    if [ -s "$LOG_DIR/skipped" ]; then
      echo "Not run after a failure: $(tr '\n' ';' <"$LOG_DIR/skipped")"
    fi
    echo "Left to GitHub: browser tests (web-e2e), wasm size (web-wasm-size), TSan (cpp-tsan)," \
      "flight check (flight-check), speed sweep (rust-speed-sweep) and the Docker images."
  )
  if [ ! -s "$LOG_DIR/failed" ]; then
    printf '%s\nAll steps that ran passed.\n' "$ending"
    return 0
  fi
  repeat="$SELF --step"
  if [ -n "${NINELIVES_VENV:-}" ]; then
    repeat="NINELIVES_VENV=$NINELIVES_VENV $repeat"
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
    printf 'FAILED %s\n  repeat: %s\n' "$name" "$command"
    log_tail "$LOG_DIR/$name.log" "$room"
    echo
  done <"$LOG_DIR/failed"
  printf '%s\n%s step(s) failed. Full logs: %s/\n' "$ending" $((count)) "$LOG_DIR"
  return 1
}

# Runs the given parts, two at once at most.
run_parts() {
  local parts=$1
  rm -rf "$LOG_DIR"
  mkdir -p "$LOG_DIR"
  # The python and cpp parts share build/cpp, so it is built once, before either starts.
  case " $parts " in
    *" python "* | *" cpp "*) logged_step cpp-build ;;
  esac
  # A part records its own failures; a status from xargs means a part itself broke.
  # shellcheck disable=SC2086
  if ! printf '%s\n' $parts | xargs -n 1 -P 2 bash "$SELF" --part; then
    die "a part stopped early; see the lines above"
  fi
  summary
}

changed_parts() {
  local base targets
  base=$(git merge-base HEAD nightly 2>/dev/null) ||
    base=$(git merge-base HEAD origin/nightly 2>/dev/null) || base=""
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
        return 0
      fi
      echo "Parts: $parts"
      run_parts "$parts"
      ;;
    --all) run_parts "$PARTS" ;;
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
    -h | --help) usage ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
}

main "$@"

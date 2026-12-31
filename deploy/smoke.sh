#!/usr/bin/env bash
# Smoke test for a running Nine Lives deploy (the Docker image in CI, or Railway later).
# Usage: deploy/smoke.sh <base-url> [off|on|down]
#        deploy/smoke.sh https://<your-app>.up.railway.app on
# The second argument says how sharing should behave: off (default, MOMENTS_UPSTREAM unset),
# on (the sharing server answers) or down (MOMENTS_UPSTREAM set, server away).
# With `on`, MOMENTS_TOKEN (if set) also checks the owner's download, and SMOKE_RATE_LIMIT=1
# checks the rate limit (it uses up this client's posts for about a minute).
# Checks: /healthz says "ok"; / is HTML titled Nine Lives; /viewer.html and /runs.html are 200; the wasm file
# the game bundle points at is served as application/wasm; /assets/ files are cached for a
# year as immutable while / is not; and /api/ (nothing stored: only refused posts).
set -euo pipefail

usage() {
  echo "usage: $0 <base-url> [off|on|down]   e.g. $0 http://localhost:8080" >&2
  exit 2
}
[ "$#" -ge 1 ] && [ "$#" -le 2 ] || usage
base="${1%/}"
sharing="${2:-off}"
case "$sharing" in off | on | down) ;; *) usage ;; esac

fail() {
  echo "FAIL: $1" >&2
  exit 1
}

# Prints the response headers of a GET, lower-cased, with CRs removed.
headers_of() {
  curl -sS -D - -o /dev/null "$base$1" | tr -d '\r' | tr 'A-Z' 'a-z'
}

# Prints the first header line named $2 (for example content-type) of path $1.
header_value() {
  headers_of "$1" | grep -m1 "^$2:" || true
}

status_of() {
  curl -sS -o /dev/null -w '%{http_code}' "$base$1"
}

# 1. Health check, the path Railway polls.
health="$(curl -sS "$base/healthz")"
[ "$health" = "ok" ] || fail "/healthz returned '$health', expected 'ok'"
echo "ok   /healthz returns ok"

# 2. The game page.
index_html="$(curl -sS "$base/")"
case "$index_html" in
  *"<title>Nine Lives</title>"*) ;;
  *) fail "/ did not contain <title>Nine Lives</title>; got: $(printf '%s' "$index_html" | head -c 200)" ;;
esac
echo "ok   / is the game page"

# 3. The training viewer page.
code="$(status_of /viewer.html)"
[ "$code" = "200" ] || fail "/viewer.html returned HTTP $code, expected 200"
echo "ok   /viewer.html returns 200"
code="$(status_of /runs.html)"
[ "$code" = "200" ] || fail "/runs.html returned HTTP $code, expected 200"
echo "ok   /runs.html returns 200"

# 4. Find the wasm file. The page links its JS bundle and the bundle names the wasm file, so
#    look through the linked scripts and, one level down, the scripts they import.
find_wasm_name() {
  local js_paths js_path body imported name
  js_paths="$(printf '%s' "$index_html" | grep -oE '/assets/[A-Za-z0-9_.-]+\.js' | sort -u || true)"
  for js_path in $js_paths; do
    body="$(curl -sS "$base$js_path")"
    name="$(printf '%s' "$body" | grep -oE '[A-Za-z0-9_.-]+\.wasm' | head -n1 || true)"
    if [ -n "$name" ]; then
      echo "$name"
      return 0
    fi
    for imported in $(printf '%s' "$body" | grep -oE '\./[A-Za-z0-9_.-]+\.js' | sort -u || true); do
      name="$(curl -sS "$base/assets/${imported#./}" | grep -oE '[A-Za-z0-9_.-]+\.wasm' | head -n1 || true)"
      if [ -n "$name" ]; then
        echo "$name"
        return 0
      fi
    done
  done
  return 1
}
wasm_name="$(find_wasm_name)" || fail "no .wasm file name found in the JS bundles linked from /"
wasm_path="/assets/$wasm_name"
code="$(status_of "$wasm_path")"
[ "$code" = "200" ] || fail "$wasm_path returned HTTP $code, expected 200"
wasm_type="$(header_value "$wasm_path" content-type)"
case "$wasm_type" in
  "content-type: application/wasm"*) ;;
  *) fail "$wasm_path content-type was '$wasm_type', expected application/wasm" ;;
esac
echo "ok   $wasm_path is served as application/wasm"

# 5. Cache headers: hashed assets are immutable, the page always revalidates.
asset_cache="$(header_value "$wasm_path" cache-control)"
case "$asset_cache" in
  *immutable*max-age=31536000* | *max-age=31536000*immutable*) ;;
  *) fail "$wasm_path cache-control was '$asset_cache', expected max-age=31536000 and immutable" ;;
esac
page_cache="$(header_value / cache-control)"
case "$page_cache" in
  *immutable*) fail "/ cache-control was '$page_cache', it must not be immutable" ;;
  *no-cache*) ;;
  *) fail "/ cache-control was '$page_cache', expected no-cache" ;;
esac
echo "ok   /assets/ is immutable, / is no-cache"

# 6. Sharing.
# Prints the status of a POST of $1 to /api/moments; extra arguments go to curl.
post_status() {
  local body="$1"
  shift
  curl -sS -o /dev/null -w '%{http_code}' --data-binary "$body" "$@" "$base/api/moments"
}
expect() {
  [ "$2" = "$3" ] || fail "$1: HTTP $2, expected $3"
  echo "ok   $1: $3"
}

case "$sharing" in
  off)
    expect "/api/health without a sharing server" "$(status_of /api/health)" 404
    expect "posting without a sharing server" "$(post_status '{}')" 404
    ;;
  down)
    code="$(status_of /api/health)"
    case "$code" in
      502 | 504) echo "ok   /api/health with the server away: $code" ;;
      *) fail "/api/health with the server away: HTTP $code, expected 502 or 504" ;;
    esac
    ;;
  on)
    health="$(curl -sS "$base/api/health")"
    [ "$health" = "ok" ] || fail "/api/health returned '$health', expected 'ok'"
    echo "ok   /api/health returns ok"
    expect "download without a token" "$(status_of /api/moments)" 401
    expect "a moment that fails the checks" "$(post_status '{}')" 422
    expect "a body over 1 KB" "$(post_status "$(printf '%2000s' x)")" 413
    if [ -n "${MOMENTS_TOKEN:-}" ]; then
      # The token is read from stdin, so it does not show in the process list.
      code="$(printf 'header = "Authorization: Bearer %s"\n' "$MOMENTS_TOKEN" \
        | curl -sS -K - -o /dev/null -w '%{http_code}' "$base/api/moments")"
      expect "download with the token" "$code" 200
    fi
    if [ "${SMOKE_RATE_LIMIT:-}" = "1" ]; then
      # A new X-Real-IP each time must not get round the limit.
      limited=""
      for attempt in $(seq 1 40); do
        code="$(post_status '{}' -H "X-Real-IP: 10.0.0.$attempt")"
        if [ "$code" = "429" ]; then
          limited="$attempt"
          break
        fi
      done
      [ -n "$limited" ] || fail "40 posts in a row were never answered 429"
      echo "ok   posts are rate limited (429 after $limited more)"
    fi
    ;;
esac

echo "All smoke checks passed for $base"

#!/bin/sh
# Run by the nginx image before nginx starts. Writes what deploy/nginx.conf.template includes
# for /api/ (docs/contracts/play-moments.md, "Sharing"):
#   MOMENTS_UPSTREAM unset  /api/ is 404 and the site is a plain static site.
#   MOMENTS_UPSTREAM=h:p    /api/ is forwarded there. The name is looked up per request, so
#                           nginx starts and serves the game while the server is away.
# Nothing under /api/ is logged; posts are rate limited per client, in memory.
set -eu

out=/etc/nginx/ninelives
mkdir -p "$out"
upstream="${MOMENTS_UPSTREAM:-}"
resolvers="${NGINX_LOCAL_RESOLVERS:-}"

off() {
  : > "$out/http.conf"
  cat > "$out/api.conf" <<'CONF'
location /api/ {
    access_log off;
    return 404;
}
CONF
}

# A wrong value turns sharing off; it never stops the game being served.
valid_upstream() {
  case "$upstream" in
    *[!]A-Za-z0-9._:[-]*) return 1 ;;
  esac
  printf '%s' "$upstream" | grep -Eq '^([A-Za-z0-9._-]+|\[[0-9A-Fa-f:]+\]):[0-9]+$'
}

if [ -z "$upstream" ]; then
  off
  exit 0
fi
if ! valid_upstream || [ -z "$resolvers" ]; then
  echo "moments-api: MOMENTS_UPSTREAM must be host:port (and DNS must be set up); /api/ is off" >&2
  off
  exit 0
fi

# Who to count a post against. Railway's edge overwrites X-Real-IP with the visitor's address
# (docs.railway.com, public networking specs). Anywhere else a client can send any X-Real-IP,
# so only the connection's own address is used.
if [ -n "${RAILWAY_ENVIRONMENT_ID:-}" ]; then
  client='map $http_x_real_ip $moments_client { default $http_x_real_ip; "" $remote_addr; }'
else
  client='map $remote_addr $moments_client { default $remote_addr; }'
fi

{
  printf '%s\n' "$client"
  cat <<'CONF'
# Only posts are counted: an empty key is not limited.
map $request_method $moments_post_client { default ""; POST $moments_client; }
limit_req_zone $moments_post_client zone=moments_posts:1m rate=30r/m;
map $limit_req_status $moments_retry_after { default ""; REJECTED 30; }
CONF
} > "$out/http.conf"

cat > "$out/api.conf" <<CONF
location /api/ {
    # Neither requests nor errors: both would record the client's address.
    access_log off;
    error_log /dev/null;

    limit_req zone=moments_posts burst=20 nodelay;
    limit_req_status 429;
    add_header Retry-After \$moments_retry_after always;
    # play.toml max_bytes: larger bodies get 413 here already.
    client_max_body_size 1k;

    # A variable in proxy_pass makes nginx look the name up when a request arrives.
    resolver $resolvers valid=10s;
    resolver_timeout 2s;
    set \$moments_upstream "http://$upstream";
    proxy_pass \$moments_upstream;
    proxy_connect_timeout 2s;
    proxy_read_timeout 30s;

    # Not passed on: the three headers that carry the visitor's address (X-Real-IP,
    # X-Forwarded-For, X-Envoy-External-Address) and Cookie. All others are.
    proxy_set_header X-Real-IP "";
    proxy_set_header X-Forwarded-For "";
    proxy_set_header X-Envoy-External-Address "";
    proxy_set_header Cookie "";
}
CONF

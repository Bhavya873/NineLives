# Static deploy of the Nine Lives web game (SPEC 11.7): build web/dist, serve it with nginx.
# No game server. With MOMENTS_UPSTREAM=host:port set, /api/ is forwarded to the sharing
# server (deploy/moments.Dockerfile). Railway builds this file; it listens on $PORT.
#
#   docker build -t ninelives .
#   docker run --rm -p 8080:8080 -e PORT=8080 ninelives

# The crates' manifests with empty sources, so that `deps` below changes only with the manifests
# and not with every edit of a crate.
FROM rust:1.99.1-bookworm AS manifests
WORKDIR /app
COPY crates crates
RUN find crates -type f ! -name Cargo.toml ! -path '*/src/lib.rs' ! -path '*/src/main.rs' -delete \
    && for file in crates/*/src/lib.rs; do : > "$file"; done \
    && for file in crates/*/src/main.rs; do echo 'fn main() {}' > "$file"; done

# The tools, npm's packages and the compiled crates are stages of their own, so that a change to one
# lock file rebuilds only what it names. GitHub caches them (.github/workflows/docker.yml).
FROM rust:1.99.1-bookworm AS tools
ARG NODE_MAJOR=22
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY rust-toolchain.toml ./
# Rustup 1.28+ no longer installs toolchains on demand, so add the wasm target explicitly.
RUN rustup target add wasm32-unknown-unknown
# The program wasm-bindgen's own releases ship: compiling it took over a minute. The version must
# match the wasm-bindgen crate in Cargo.lock (python/tests/test_rust_version.py). For a new one,
# take both checksums from the .sha256sum files of its GitHub release.
ARG WASM_BINDGEN_VERSION=0.2.129
RUN machine="$(uname -m)" \
    && case "$machine" in \
        x86_64) sha=82d12bb940e2d4e72e0d5605387fc1b8ca179044e012b620f0ce4e7440e8320e ;; \
        aarch64) sha=2ed4351c35dd9440308bbb02767d47ea278efe851a52465300f3c94f5b6c2a87 ;; \
        *) echo "no wasm-bindgen checksum for $machine" >&2; exit 1 ;; \
    esac \
    && name="wasm-bindgen-${WASM_BINDGEN_VERSION}-$machine-unknown-linux-musl" \
    && curl -fsSL --retry 3 -o /tmp/wasm-bindgen.tar.gz \
        "https://github.com/wasm-bindgen/wasm-bindgen/releases/download/${WASM_BINDGEN_VERSION}/$name.tar.gz" \
    && echo "$sha  /tmp/wasm-bindgen.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/wasm-bindgen.tar.gz -C /usr/local/cargo/bin --strip-components=1 "$name/wasm-bindgen" \
    && rm /tmp/wasm-bindgen.tar.gz

FROM tools AS modules
COPY web/package.json web/package-lock.json web/.npmrc web/
RUN cd web && npm ci

FROM tools AS deps
COPY Cargo.toml Cargo.lock ./
COPY --from=manifests /app/crates crates
RUN cargo build --locked -p nl-wasm --target wasm32-unknown-unknown --profile wasm-release
COPY --from=modules /app/web web

FROM deps AS build
COPY crates crates
COPY assets assets
COPY configs configs
COPY courses courses
COPY models models
# Cargo compares file times, and the checkout can be older than the empty sources built above.
RUN find crates -name '*.rs' -exec touch {} +
COPY web web
WORKDIR /app/web
RUN npm run wasm:release && npm run build && npm run size

FROM nginx:1.27-alpine
# nginx expands ${PORT} in templates at start-up (the official image's envsubst step).
ENV PORT=8080
# Has the image export the container's DNS servers, which deploy/moments-api.sh needs.
ENV NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY deploy/moments-api.sh /docker-entrypoint.d/40-moments-api.sh
RUN chmod 755 /docker-entrypoint.d/40-moments-api.sh
COPY deploy/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/web/dist /usr/share/nginx/html
EXPOSE 8080

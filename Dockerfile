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

# The tools and the compiled dependencies. GitHub caches this stage (.github/workflows/docker.yml).
FROM rust:1.99.1-bookworm AS deps
ARG NODE_MAJOR=22
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY rust-toolchain.toml Cargo.toml Cargo.lock ./
# wasm-bindgen-cli must match the wasm-bindgen crate in Cargo.lock.
# Rustup 1.28+ no longer installs toolchains on demand, so add the wasm target explicitly.
RUN rustup target add wasm32-unknown-unknown \
    && version="$(grep -A1 '^name = "wasm-bindgen"$' Cargo.lock | sed -n 's/version = "\(.*\)"/\1/p')" \
    && cargo install wasm-bindgen-cli --version "$version" --locked
COPY web/package.json web/package-lock.json web/.npmrc web/
RUN cd web && npm ci
COPY --from=manifests /app/crates crates
RUN cargo build --locked -p nl-wasm --target wasm32-unknown-unknown --profile wasm-release

FROM deps AS build
COPY crates crates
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

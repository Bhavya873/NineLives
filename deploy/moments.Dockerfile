# The sharing server (docs/contracts/play-moments.md), a Railway service of its own; see
# docs/DEPLOY-MOMENTS.md. Moments are kept in /data, which must be a volume.
#
#   docker build -f deploy/moments.Dockerfile -t ninelives-moments .
#   docker run --rm -p 8090:8090 -e MOMENTS_TOKEN="$(openssl rand -hex 32)" \
#     -v moments:/data ninelives-moments

# The crates' manifests with empty sources, so that `deps` below changes only with the manifests
# and not with every edit of a crate.
FROM rust:1.99.1-alpine AS manifests
WORKDIR /app
COPY crates crates
RUN find crates -type f ! -name Cargo.toml ! -path '*/src/lib.rs' ! -path '*/src/main.rs' -delete \
    && for file in crates/*/src/lib.rs; do : > "$file"; done \
    && for file in crates/*/src/main.rs; do echo 'fn main() {}' > "$file"; done

# The compiled dependencies. GitHub caches this stage (.github/workflows/docker.yml).
FROM rust:1.99.1-alpine AS deps
WORKDIR /app
COPY rust-toolchain.toml Cargo.toml Cargo.lock ./
COPY --from=manifests /app/crates crates
RUN cargo build --release --locked -p nl-moments

FROM deps AS build
COPY crates crates
COPY configs configs
COPY courses courses
COPY models models
# Cargo compares file times, and the checkout can be older than the empty sources built above.
RUN find crates -name '*.rs' -exec touch {} +
RUN cargo build --release --locked -p nl-moments

FROM alpine:3.21
RUN apk add --no-cache su-exec \
    && adduser -D -H -u 10001 moments \
    && mkdir /data \
    && chown moments:moments /data
COPY --from=build /app/target/release/nl-moments /usr/local/bin/nl-moments
COPY deploy/moments-entrypoint.sh /usr/local/bin/moments-entrypoint.sh
RUN chmod 755 /usr/local/bin/moments-entrypoint.sh
ENV PORT=8090 MOMENTS_FILE=/data/moments.jsonl
EXPOSE 8090
USER moments
CMD ["moments-entrypoint.sh"]

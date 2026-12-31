# The sharing server (docs/contracts/play-moments.md), a Railway service of its own; see
# docs/DEPLOY-MOMENTS.md. Moments are kept in /data, which must be a volume.
#
#   docker build -f deploy/moments.Dockerfile -t ninelives-moments .
#   docker run --rm -p 8090:8090 -e MOMENTS_TOKEN="$(openssl rand -hex 32)" \
#     -v moments:/data ninelives-moments

FROM rust:1.99.1-alpine AS build
WORKDIR /app
COPY rust-toolchain.toml Cargo.toml Cargo.lock ./
COPY crates crates
COPY configs configs
COPY courses courses
COPY models models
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

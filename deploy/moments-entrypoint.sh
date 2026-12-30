#!/bin/sh
# Starts the sharing server as the unprivileged user `moments`. Railway mounts a volume as
# root; with RAILWAY_RUN_UID=0 this hands /data to `moments` first, then drops root.
set -eu

if [ "$(id -u)" = 0 ]; then
  chown -R moments:moments /data
  exec su-exec moments nl-moments
fi
exec nl-moments

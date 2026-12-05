#!/usr/bin/env bash
# Copyright IBM Corp. 2025, 2026
#
# Run the demo database in Docker and fill it from this repository.
#
#     SOLIS_RO_PASSWORD=... ./run.sh            # start (or restart) and build
#     ITBENCH_CASES_DIR=/data/ukg-estate/corpus SOLIS_RO_PASSWORD=... ./run.sh
#
# Listens on 127.0.0.1:${SOLIS_PG_PORT:-5433}, database `solis`. The GraphQL server connects as
# the read-only role: postgresql://solis_ro:$SOLIS_RO_PASSWORD@127.0.0.1:5433/solis
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
repo="$(dirname "$here")"
name="${SOLIS_PG_CONTAINER:-solis-data-pg}"
port="${SOLIS_PG_PORT:-5433}"
cases="${ITBENCH_CASES_DIR:-$repo/simulated/itbench-cases}"
: "${SOLIS_RO_PASSWORD:?set SOLIS_RO_PASSWORD, the password of the read-only role}"

docker build -q -t solis-data-pg "$here" >/dev/null
docker rm -f "$name" >/dev/null 2>&1 || true
mounts=(-v "$repo:/repo:ro" -v "${name}-data:/var/lib/postgresql/data")
[ -d "$cases" ] && mounts+=(-v "$cases:/cases:ro")
docker run -d --name "$name" --restart unless-stopped -p "127.0.0.1:$port:5432" \
  -e POSTGRES_PASSWORD="$(head -c 24 /dev/urandom | base64 | tr -dc A-Za-z0-9)" -e POSTGRES_DB=solis \
  "${mounts[@]}" solis-data-pg >/dev/null
# Ask over TCP: on first start the image runs a temporary, socket-only server to initialise the
# database, then restarts it, so a socket check can pass just before that server shuts down.
for _ in $(seq 90); do docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres -d solis && break; sleep 1; done
docker exec -e PGUSER=postgres -e PGDATABASE=solis -e ITBENCH_CASES_DIR=/cases \
  -e SOLIS_RO_PASSWORD="$SOLIS_RO_PASSWORD" "$name" bash /repo/postgres/build_db.sh
echo "ready: postgresql://solis_ro:***@127.0.0.1:$port/solis"

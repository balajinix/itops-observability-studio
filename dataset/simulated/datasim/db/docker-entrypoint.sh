#!/usr/bin/env bash
# Copyright IBM Corp. 2025, 2026
#
# First-boot init and startup for Postgres, replacing the stock `postgres:16`
# image entrypoint.
#
# A copy of the Unified Knowledge Graph DAL's entrypoint
# (unified-knowledge-graph: ukg/dal/docker/docker-entrypoint.sh), so datasim's
# database starts the way the DAL's does. datasim owns this copy now: a change
# there does not reach here, and none is needed unless the init contract below
# changes.
#
# We moved off `postgres:16` (Debian) to ubi10-minimal because Debian's perl
# stack carried 16 of the image's 19 CRITICAL findings, none of which had a
# published fix. UBI's own repos ship only the Postgres *client*, so the server
# comes from PGDG. What PGDG does not ship is the Docker-image conventions the
# rest of this repo is built around, so we reimplement the two we actually use:
#
#   1. initdb on first boot when PGDATA is empty
#   2. running /docker-entrypoint-initdb.d/*.sql on that first boot only
#
# Everything the stock entrypoint does that we do NOT use is deliberately absent
# rather than ported: no gosu step-down (the image already runs as a non-root
# user, so there is nothing to drop), no PGDATA bootstrapping from a mounted
# tarball, no replication setup.
#
# Idempotent: a PGDATA that already contains PG_VERSION is left completely
# alone, which is what makes a data-baked ("self-contained") image work. That
# image ships a populated PGDATA and must never be re-initialised.
set -euo pipefail

PGDATA="${PGDATA:-/var/lib/postgresql/data}"
PGBIN=/usr/pgsql-16/bin
POSTGRES_DB="${POSTGRES_DB:-postgres}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"
POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-}"
# `trust` is what the compose and Helm deployments use: Postgres is not exposed
# outside the pod, and the GraphQL server talks to it over the Unix socket.
POSTGRES_HOST_AUTH_METHOD="${POSTGRES_HOST_AUTH_METHOD:-trust}"
SOCKET_DIR="${PGHOST:-/var/run/postgresql}"

log() { echo "[dal-entrypoint] $*"; }

mkdir -p "$SOCKET_DIR" "$PGDATA" 2>/dev/null || true

# Postgres refuses to start on a PGDATA that is group- or world-readable. A
# volume mounted in by Kubernetes arrives 0775 with an fsGroup, so fix the mode
# rather than let the server exit with a message most people have not seen.
chmod 0700 "$PGDATA" 2>/dev/null || true

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  log "PGDATA ($PGDATA) is empty; running initdb"

  # --auth-local=trust so the co-located GraphQL server can connect over the
  # socket as the superuser, which is what serve-graphql.sh expects.
  #
  # The locale defaults to en_US.UTF-8 to match what the Debian image used, so a
  # cluster created here sorts and compares identically to one created before
  # this change. Collation differences between the two would show up as changed
  # ORDER BY results and index behaviour, not as an error, so this matters more
  # than it looks.
  PWFILE=""
  if [ -n "$POSTGRES_PASSWORD" ]; then
    PWFILE="$(mktemp)"
    printf '%s' "$POSTGRES_PASSWORD" > "$PWFILE"
  fi
  "$PGBIN/initdb" -D "$PGDATA" -U "$POSTGRES_USER" \
    --auth-local=trust --auth-host="$POSTGRES_HOST_AUTH_METHOD" \
    ${PWFILE:+--pwfile="$PWFILE"} \
    --encoding=UTF8 --locale="${POSTGRES_LOCALE:-en_US.UTF-8}" >/dev/null
  [ -n "$PWFILE" ] && rm -f "$PWFILE"

  echo "listen_addresses = '*'"            >> "$PGDATA/postgresql.conf"
  echo "unix_socket_directories = '$SOCKET_DIR'" >> "$PGDATA/postgresql.conf"
  echo "host all all all $POSTGRES_HOST_AUTH_METHOD" >> "$PGDATA/pg_hba.conf"

  # Bring the server up on the socket ONLY for the duration of the init
  # scripts. Binding no TCP port means nothing outside the container can
  # connect to a half-initialised database, which is the reason the stock
  # entrypoint does the same two-phase start.
  log "starting temporary server for initdb scripts"
  "$PGBIN/pg_ctl" -D "$PGDATA" -o "-c listen_addresses='' -c unix_socket_directories=$SOCKET_DIR" -w start >/dev/null

  if [ "$POSTGRES_DB" != "postgres" ]; then
    log "creating database $POSTGRES_DB"
    "$PGBIN/createdb" -h "$SOCKET_DIR" -U "$POSTGRES_USER" "$POSTGRES_DB"
  fi

  # Same contract as the stock image: *.sql and *.sh in lexical order, against
  # POSTGRES_DB, on first init only. This is how 01-schema.sql and 02-role.sql
  # create the `itbench` schema that PostGraphile introspects.
  shopt -s nullglob
  for f in /docker-entrypoint-initdb.d/*; do
    case "$f" in
      *.sql)
        log "running $f"
        "$PGBIN/psql" -h "$SOCKET_DIR" -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
          -v ON_ERROR_STOP=1 --no-psqlrc -f "$f" >/dev/null
        ;;
      *.sh)
        log "sourcing $f"
        # shellcheck disable=SC1090
        . "$f"
        ;;
      *) log "ignoring $f" ;;
    esac
  done
  shopt -u nullglob

  log "stopping temporary server"
  "$PGBIN/pg_ctl" -D "$PGDATA" -m fast -w stop >/dev/null
  log "init complete"
else
  log "PGDATA already initialised; skipping initdb"
fi

# A postmaster.pid left by a server that did not shut down cleanly names a PID
# from the previous container. In this one that number usually belongs to
# something else (supervisord starts the GraphQL server right beside us), and
# Postgres, seeing the PID alive, refuses to start: "lock file postmaster.pid
# already exists". supervisord then gives up after a few tries and the DAL stays
# down until someone deletes the file by hand. Nothing in a fresh container can
# be a postmaster on this PGDATA unless that PID is a postgres process, so the
# file is removed when it is not.
if [ -f "$PGDATA/postmaster.pid" ]; then
  stale_pid=$(head -1 "$PGDATA/postmaster.pid" 2>/dev/null || true)
  if [ -z "$stale_pid" ] || [ "$(cat "/proc/${stale_pid}/comm" 2>/dev/null)" != "postgres" ]; then
    log "removing stale postmaster.pid (PID ${stale_pid:-none} is not a running postgres)"
    rm -f "$PGDATA/postmaster.pid"
  fi
fi

log "starting postgres"
exec "$PGBIN/postgres" -D "$PGDATA"

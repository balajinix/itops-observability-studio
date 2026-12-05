# shellcheck shell=bash
# Copyright IBM Corp. 2025, 2026
#
# The read-only role the estate API connects as, over TCP with a password. Sourced
# by the entrypoint after the schema exists, while the temporary server is up,
# so $PGBIN, $SOCKET_DIR, $POSTGRES_USER and $POSTGRES_DB are its own. Without a
# password set, the role is not created and nothing can read the schema but the
# superuser, which is the failure to want: an API that cannot connect
# says so, one connected as the superuser would hide it.

# Set by the entrypoint that sources this file.
# shellcheck disable=SC2154
if [ -n "${DATASIM_RO_PASSWORD:-}" ]; then
  # The password reaches the SQL as a psql variable, which psql quotes; it is
  # never spliced into the text.
  "$PGBIN/psql" -h "$SOCKET_DIR" -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
    -v ON_ERROR_STOP=1 --no-psqlrc -v pw="$DATASIM_RO_PASSWORD" >/dev/null <<'SQL'
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'datasim_ro') THEN
    CREATE ROLE datasim_ro LOGIN;
  END IF;
END $$;
ALTER ROLE datasim_ro PASSWORD :'pw';
GRANT USAGE ON SCHEMA datasim TO datasim_ro;
GRANT SELECT ON ALL TABLES IN SCHEMA datasim TO datasim_ro;
ALTER DEFAULT PRIVILEGES IN SCHEMA datasim GRANT SELECT ON TABLES TO datasim_ro;
SQL
fi

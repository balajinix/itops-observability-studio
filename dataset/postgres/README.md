# The demo database

All of the demo's stored data lives in one Postgres database, `solis`, built from this
repository. The solis-dal-ai GraphQL server (Apollo) is the only thing that reads it. It
connects as the read-only role `solis_ro` and answers the agents' GraphQL queries with SQL.

| Schema | Built from | Tables |
|---|---|---|
| `recorded` | `../recorded/*.json` | `response`: one row per GraphQL root field (`root_field`, `recordings`, `doc`) |
| `itom` | the ITOM world generator, `../simulated/datasim/itom` (seeded, so every build is identical) | datasim's tables (`../simulated/datasim/db/schema.sql`): Turbonomic, Concert, Instana and Kubernetes records |
| `itbench` | the ITBench cases in `../simulated/itbench-cases`, taken apart by `../simulated/datasim/itbench/decompose.py` | the same tables: Instana, ServiceNow and Kubernetes records |

Each datasim table holds one product record per row: the record as the product returns it, in
`doc`, next to the columns it is looked up by.

## Build it

With Docker:

```bash
SOLIS_RO_PASSWORD=... ./run.sh        # Postgres 16 on 127.0.0.1:5433, built and loaded
```

Into an existing Postgres, as a superuser:

```bash
PGHOST=... PGUSER=postgres PGDATABASE=solis SOLIS_RO_PASSWORD=... ./build_db.sh
```

`build_db.sh` loads each estate with datasim's own loader (into schema `datasim`), then renames
the schema, so the tables are exactly datasim's. Re-running it replaces everything. Set
`ITBENCH_CASES_DIR` to load ITBench cases from somewhere other than `../simulated/itbench-cases`.
The seven ITBench cases the demo used must be downloaded separately (see above).

Then start the GraphQL server with
`SOLIS_DATA_PG_URL=postgresql://solis_ro:$SOLIS_RO_PASSWORD@127.0.0.1:5433/solis`.

## Status (2026-12-02)

- `build_db.sh` was tested against a local Postgres. It built the full ITOM estate, one
  synthetic ITBench case and the six recordings. The GraphQL server's answers from it matched
  its earlier answers from the simulators' REST APIs, value for value.
- `run.sh` (the Docker wrapper) hasn't been run yet, because Docker wasn't available.
- The seven ITBench cases aren't in this repository yet. Before they are committed, check them
  for Kubernetes Secret values. The GraphQL server never serves those values, but the raw cases
  may hold them.

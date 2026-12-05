# datasim's database

datasim's own Postgres, holding schema `datasim`: one table per kind of record a
product in the simulated estate serves, each row the record as the product returns
it beside the columns it is looked up by. UKG's own stores never hold simulator
data. See the Unified Knowledge Graph's `docs/plans/itbench-through-data-sources.md`.

| File | What |
|---|---|
| `schema.sql` | the tables: Kubernetes clusters and objects; Instana snapshots, services, endpoints, traces, events, application perspectives, releases and SLOs; ServiceNow incidents; Turbonomic's and Concert's records (the ITOM estate's); and a load record |
| `02-role.sh` | the read-only role `datasim_ro`, which the estate API (`../itbench/api`) connects as |
| `load.py` | takes the corpus apart (`../itbench/decompose.py`), or with `--itom` generates the ITOM estate (`../itom/estate.py`), applies the schema and replaces every table in one transaction |
| `Dockerfile` | the `datasim-db` image; the `load-estate` Job runs `load.py` in it |
| `docker-entrypoint.sh` | initdb on an empty volume, then the init scripts, then postgres: a copy of the UKG DAL's |

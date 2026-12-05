# ITOps Observability Studio

A multi-agent demo for IT operations data. Ask questions in plain language about
an IT estate (applications, incidents, certificates, cost actions), and a set of
agents answers them over one GraphQL API: they write the query, draw a chart or
dashboard, map between schemas, decide what trace data to keep, and read the
answer aloud.

## What is in this repository

| Folder | What it is | Port |
|---|---|---|
| `web/` | The demo's web UI (FastAPI + a single-page app) in front of the orchestrator | 8090 |
| `a2a_host_agent/` | The orchestrator (Google ADK), which routes each request to an agent over A2A | 8080 |
| `graphql_query_agent/` | Turns a question into a GraphQL query and runs it | 8001 |
| `schema_mapping_agent/` | Maps fields between product schemas | 8002 |
| `dashboard_agent/` | Draws charts and dashboards from query results | 8003 |
| `trace_pruning_agent/` | The data lifecycle agent: what trace data to keep or sample | 8004 |
| `narration_agent/` | Reads an answer aloud with a local voice model | 8005 |
| `graphql_server/` | Apollo GraphQL server that answers from the demo Postgres database | 4000 |
| `dataset/` | The data behind the demo (recorded and simulated IT estates) and the evaluation questions. See [`dataset/README.md`](dataset/README.md) | |
| `evaluation/` | Scripts that run the evaluation questions against the agents | |
| `common/`, `demo/` | Shared helpers and an older demo front end | |

```
browser ─→ web/ ─→ orchestrator ─A2A─→ agents ─→ graphql_server/ ─SQL─→ Postgres (built from dataset/)
```

## Live demo

https://itops-studio-541840796233.asia-south1.run.app (Google Cloud Run; it scales to zero, so
the first request after an idle spell takes a minute or two). How it is deployed:
[`deploy/README.md`](deploy/README.md).

## Running it locally

1. Build the demo database: `cd dataset/postgres && SOLIS_RO_PASSWORD=... ./run.sh`
   (Postgres 16 on port 5433, see [`dataset/postgres/README.md`](dataset/postgres/README.md)).
2. Build the GraphQL server: `cd graphql_server && npm ci && npm run build`.
3. Copy `.env.example` into each agent folder as `.env` and fill in the keys.
4. In each agent folder: `uv venv && uv sync --no-editable --link-mode=copy`.
5. `./start_all_agents.sh` (and `./stop_all_agents.sh`). Open http://localhost:8090/.

## Known gaps

- The agents import an agent-analytics logging SDK that is not public. `deploy/stubs` holds a
  no-op stand-in; put it on `PYTHONPATH` (the container does).
- The schema mapping agent depends on a schema-mapping toolkit that is not public, so the
  deployed demo leaves it out.
- Spoken summaries and chart explanations use a model gateway when `LITELLM_BASE` is set;
  without it they read an extract of the answer.

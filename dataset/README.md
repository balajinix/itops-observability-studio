# Dataset

The data behind the solis-dal-ai ITOps multi-agent demo, and the questions used to evaluate it.

The demo's agents get their data through one GraphQL server, solis-dal-ai's
`graphql_server/`, which runs on Apollo. Everything the server answers from is stored in one
Postgres database built from this repository ([`postgres/`](postgres/)). The server reads that
database directly with SQL, and labels every answer with its source in
`extensions.solisDataSource`.

| Source | Folder | What it is | Database schema | GraphQL root fields |
|---|---|---|---|---|
| **Recorded** | [`recorded/`](recorded/) | Real Concert, Instana and Turbonomic responses from test installations, recorded in 2025 | `recorded` | 6 |
| **Simulated** | [`simulated/`](simulated/) | Two made-up but consistent IT estates: ITBench (from ITBench incident cases) and ITOM (a seeded generated world), stored as the products' own records | `itbench`, `itom` | 8 `itbench_*` and 11 `itom_*` |
| **Generated** | none | For the remaining root fields, the GraphQL server makes up values from the schema types with a fixed seed. Nothing is stored. | none | the rest of the 90 |

```
recorded/*.json ──────────────┐
simulated/ (ITOM generator) ──┼─ postgres/build_db.sh ─→ Postgres "solis" ─SQL→ Apollo GraphQL server ─→ agents
simulated/ + ITBench cases ───┘
```

## Evaluation questions

| File | What |
|---|---|
| `evaluation/itops_dataset.jsonl` | The 351 requests used to evaluate the demo: 30 GraphQL query, 289 schema mapping, 29 visualization and 3 data lifecycle |
| `evaluation/itops_dataset_sample.jsonl` | The 92-request sample reported in the demo paper: every non-mapping request, plus 30 mapping requests drawn with seed 2026 |
| `evaluation/itops_dataset_smoke.jsonl` | Two requests to check the harness actually runs the agents before a full run |
| `itops_dataset.jsonl` | The earlier version (319 requests: query and schema mapping only), kept unchanged |

To run the evaluation, use `evaluation/eval.py` and `evaluation/analyze_run.py`.

# ITBench, taken apart into source records

The one place in the repository that knows ITBench. `decompose.py` reads the
ITBench cases and writes what the products watching them would have reported;
`../db/load.py` puts it in datasim's own Postgres, and the estate API (`api/`)
serves it as Instana's REST API, ServiceNow's Table API and each cluster's
Kubernetes API, which UKG's IT Bench release reads through its source adapters. See the Unified Knowledge Graph's
`docs/source-contracts/`.

| Table | Product | Holds |
|---|---|---|
| `k8s_clusters`, `k8s_objects` | Kubernetes API | each case's cluster, and every object as the API would list it, served by the estate API under `/k8s/{cluster}` (Secrets without their values) |
| `instana_snapshots` | Instana infrastructure | cluster, namespaces, nodes, workloads, pods, services, volumes, a host per node |
| `instana_services`, `instana_endpoints`, `instana_traces` | Instana application monitoring | services, one endpoint per operation, and every trace with its spans, from the raw spans. Calls are not pre-aggregated: UKG derives them from the spans' parents |
| `instana_events` | Instana events | the Prometheus alerts, as issues on the entity their labels name |
| `servicenow_incidents` | ServiceNow | one ticket per case, opened at handover, its `correlation_id` the Instana event firing in the application then |

Each case ran on its own cluster, so each becomes one, named after the token in
its API server's address. kops named the clusters after the account that made
them; every occurrence of that name is rewritten, and the output is checked to
hold none.

Kubernetes objects are the captured object stream, newest per uid, completed by
the object fields ITBench's topology tool read where the stream misses one. The
topology graph itself is never used: UKG derives relations from the objects.
Services, endpoints and traces come from the raw spans, since the trace snapshots
are a sample.

The Unified Knowledge Graph's `ukg/compare/coverage.py` checks the output against the NBS-PoC ground truth:
on the seven cases, all 4,422 entities and all 616 CALLS edges are covered.

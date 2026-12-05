# datasim: the data source APIs, replicated

ServiceNow and Dynatrace are SaaS and cannot be self-hosted, so this is not an
install. It answers the nine endpoints `dal-mcp` actually calls, from a seed on
disk, so there is somewhere we are permitted to write.

| File | What |
|---|---|
| `api.py` | the nine endpoints; `handle()` is pure, so tests need no socket |
| `snquery.py` | ServiceNow's encoded query language: operators, `^OR`, `^NQ`, `ORDERBY`, dot-walks |
| `dtquery.py` | Dynatrace's selectors, timeframes, metric selectors and page keys |
| `estate.py` | what the API and simulator share: the CMDB class hierarchy, the metric catalogue, generated versus captured |
| `store.py` | JSON per collection, mtime-aware because two processes share it |
| `perturb.py` | the simulator: moves the estate every five minutes |
| `episodes.py` | stories the simulator plays out over several ticks, cause before effect |
| `scenarios.py` | the corner cases, each with what the pipeline should make of it |
| `seed_from_registry.py` | generates the estate that overlaps Kubernetes, plus every scenario |
| `sync_upstream.py` | the nightly re-sync, run as a CronJob |
| `scrub.py` | replaces named people with stable handles |
| `db/` | datasim's own Postgres, schema `datasim`: the simulated estate's raw records, and the loader that fills it |
| `itbench/` | the only code that knows ITBench: takes its cases apart into Kubernetes, Instana and ServiceNow records |
| `itbench/api/` | the estate API: those records as Instana's REST API and ServiceNow's Table API, for the IT Bench release |
| `seed/` | the estate itself |

**Why it exists.** Upstream is read-only to us: every one of `dal-mcp`'s 22
data source tools is a get, query or list. Repeated capture only produces history if
something changes between captures, so perturbation needs a copy we own.

**The fidelity test is UKG's own source adapters**, unmodified, pointed here
(`contract/tests/` at the repository root, against the calls UKG writes down in
its `docs/source-contracts/`). The replica is right when they read every source
as they would upstream: checkable rather than an opinion. That test found the ninth endpoint:
`get_record` builds `/api/now/table/{table}/{sys_id}` with an f-string, so
grepping for literal paths never finds it.

**Every parameter is honoured or refused.** dal-mcp passes its caller's query,
selectors and timeframe through verbatim, and the caller is an agent that has
read the products' own documentation. The first replica implemented three ServiceNow
operators and one Dynatrace predicate, and answered everything else with a 200
and a different question's answer: `ORDERBYDESCsys_updated_on` returned no
incidents, `cmdb_ci` (the default class of every CMDB tool) was empty, and page
two of a filtered entity read came from the unfiltered collection. Now a
parameter we do not implement is the product's own 400, and
`tests/test_datasim_query.py` holds each case.

**Generated and captured records share every table.** Captured records are what
the real instance held, and the nightly re-sync replaces them. Generated records
are ours, and carry `_generated` (or, on the CIs the seeder writes,
`discovery_source: Kubernetes`) so the re-sync keeps them. Keys starting with an
underscore are the replica's bookkeeping and never leave the API.

**The estate is built to be disagreed about.** `seed/topology.json` holds the
application services, who calls whom, and six of the cluster's nodes, all taken
from the committed CEG baseline. The seeder turns that into service and server
CIs, `cmdb_rel_ci` dependencies, and Dynatrace services, process group instances
and hosts with their relationships, each product under its own identifiers.
Then it adds every scenario in `scenarios.py`: a correlation id with a namespace
in front, a subclass nobody put in the vocabulary, a second CI claiming the same
service, a name shared by two CIs, a retired CI, a server known only by its
hostname. Each carries the outcome the registry should reach, and
`tests/test_datasim_scenarios.py` runs them through the registry's own merge
code, from a Unified Knowledge Graph checkout. Where the pipeline does not yet do what a scenario says, the expectation
is marked `pending` with the change that will close it, and the test lists the
gaps.

**Episodes make the estate causal.** Random moves give motion; episodes give
stories whose records point at each other in the right order. A deployment
regression writes a change request, then the deployment event, then a latency
shift, a Dynatrace problem, and an incident `caused_by` the change and
correlated with the problem, then the rollback and recovery. A cascade links
every caller's incident to the root one. A flapping service reopens its
incident rather than filing a new one each time. Rename, decommission and
maintenance episodes put the estate back when they end. `DATASIM_EPISODES`
chooses which run.

Stdlib only, no framework. Nine read endpoints do not earn a dependency.

# Simulated IT estates (ITBench and ITOM)

The demo's `itbench_*` and `itom_*` GraphQL fields answer from two simulated IT estates. Both
are made up but consistent: the same pod, image or host appears in every product that would see
it. This folder holds the code that builds them. `../postgres/build_db.sh` loads them into the
demo database, as schemas `itbench` and `itom`.

This is a **copy of the parts of datasim that build the estates**, taken from the Unified
Knowledge Graph's datasim repository at commit `fddd333` (2026-11-29). The demo reads the estates
straight from Postgres through its own GraphQL server, so the following were left out:
- datasim's REST "estate API", which served the estates as the products' REST APIs, and its
  helm chart;
- the ServiceNow and Dynatrace replica (`datasim/api.py`, `perturb.py`, `seed/` and its sync);
- the ITBench-lite corpus store with PostGraphile and its MCP server;
- the products' MCP servers;
- UKG's source-adapter contracts;
- the build and deploy scripts.

Some upstream READMEs copied here still mention the estate API. Those mentions describe
datasim, not this repository. `datasim/README.upstream.md` is the original README of the
`datasim/` folder.

| Estate | Where its data comes from | Records |
|---|---|---|
| **itbench** | ITBench incident cases (9, 16, 21, 25, 33, 81 and 91), taken apart by `datasim/itbench/decompose.py` into the records the products watching them would hold | Instana (snapshots, services, endpoints, traces, events), ServiceNow incidents, each cluster's Kubernetes objects |
| **itom** | A seeded, generated world (`datasim/itom/world.py`): two clusters, a VM estate, robot-shop, airline and green-airline, with five hard cases | Instana, Turbonomic (actions, entities, supply chains), Concert (applications, versions, certificates, CVE findings, exposures, actions, postures) and Kubernetes; `datasim/itom/CONTRACT.md` lists the products' routes the records follow |

- `datasim/db/`: datasim's table layout (`schema.sql`) and `load.py`, which fills it. The
  `--itbench <cases> --cases ...` flags load ITBench cases, and `--itom` loads the ITOM world.
- `datasim/itbench/decompose.py`: takes ITBench cases apart.
- `datasim/itom/`: generates the ITOM world and each product's view of it.

## Tests

`python3 run_tests.py` runs the decomposer's tests and the ITOM generator's tests (deterministic
ids, the five hard cases, the products' views). Both passed on 2026-12-02.

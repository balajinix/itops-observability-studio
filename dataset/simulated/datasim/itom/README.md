# The ITOM estate

A generated, seeded estate that release `datasim-itom` serves as IBM
Instana's, IBM Turbonomic's and IBM Concert's REST APIs (and each cluster's
Kubernetes API), so the Unified Knowledge Graph can read ITOM's products before
it has credentials for the real ones, and ITOM's own DAL can be pointed at the
same estate for a baseline graph. When credentials arrive, UKG's URLs move to
the real products and nothing else changes. `CONTRACT.md` lists every call
served.

It is one world seen through four products, so cross-product identity has
something real to join on: a pod's uid is the same in the Kubernetes API,
Instana and Turbonomic; a container's image digest is the one Concert's build
artifact for that version records; a host's FQDN is the same in all three.
The estate is modelled on ITOM's demo applications. It holds no real person
and no customer: owners are teams, every name is under `itom-lab.example.com`.

| File | What |
|---|---|
| `world.py` | the world: clusters, VMs, hypervisors, applications and their versions, workloads, pods, containers, databases. Seeded (`SEED`), so every run is the same |
| `k8s_view.py` | the Kubernetes API's objects |
| `instana_view.py` | Instana's snapshots, services, endpoints, traces, events, application perspectives, releases and SLOs |
| `turbo_view.py` | Turbonomic's targets, entities, supply chain and actions |
| `concert_view.py` | Concert's applications, versions, environments, deployments, components, CVE findings, exposures, infrastructure components, certificates, actions and postures |
| `estate.py` | writes them all as JSON lines, one file per table (`python3 estate.py OUT_DIR`) |
| `contract/` | the response schemas the routes are held to, vendored from the products' specs (`vendor.py`), and the checker (`schema_check.py`) |
| `CONTRACT.md` | every route, its paging, the spec operation it mirrors and the DAL client call it answers |

`../db/load.py --itom` generates the estate and loads it into datasim-db, the
way the ITBench estate is loaded; the chart runs it when `estate.source` is
`itom` (`helm/values-itom.yaml`). The estate API (`../itbench/api/`) serves
both estates from the same tables.

## What it holds

**Infrastructure.** Two Kubernetes clusters on vSphere: `k3s-main` (k3s,
containerd, 1 server and 4 agents, datacenter dc-north) and `ocp-east`
(OpenShift, cri-o, 3 masters and 3 workers, dc-east). Four hypervisors, three
datastores, and a standalone estate of four database VMs (`db-vm-01` to
`db-vm-04`). Every node is named by its FQDN and its providerID names its
vSphere VM.

**Applications.**

| Application | Business unit | Owner | Services | Databases | Versions (deployed to) |
|---|---|---|---|---|---|
| robot-shop | Retail Digital | storefront-team | web, cart, catalogue, user, payment, shipping, ratings, dispatch, redis, rabbitmq | mongodb (db-vm-01), mysql (db-vm-02) | 2.0.4; 2.1.0 (k3s-main/robot-shop); 2.2.0 (ocp-east/robot-shop) |
| airline | Travel Services | booking-platform-team | airline-ui, flight-search, booking, checkin, loyalty, pricing, notification, payment-gateway | airline-db, PostgreSQL (db-vm-03) | 1.3.2; 1.4.0 (ocp-east/airline) |
| green-airline | Sustainability Programs | green-travel-team | green-web, green-booking, carbon-calc, green-loyalty, green-api | green-postgres (a StatefulSet) | 0.9.1; 1.0.0 (k3s-main/green-airline) |

Beside them, on each cluster: CoreDNS and metrics-server in kube-system, a
node exporter and the Instana agent on every node, kubeturbo, two workloads in
`default`, and a load generator in `load-gen` that drives robot-shop.

## Counts

**Kubernetes** (both clusters): 2 clusters, 18 Namespaces, 11 Nodes, 41
Deployments, 41 ReplicaSets, 5 StatefulSets, 4 DaemonSets, 523 Pods, 46
Services, 5 PersistentVolumeClaims, 5 PersistentVolumes (699 objects).

**Instana**: 1,193 snapshots (2 kubernetesCluster, 18 kubernetesNamespace, 11
kubernetesNode, 15 host, 41 kubernetesDeployment, 5 kubernetesStatefulSet, 4
kubernetesDaemonSet, 523 kubernetesPod, 283 containerd, 242 crio, 46
kubernetesService, 1 mySqlDatabase, 1 mongoDb, 1 postgreSqlDatabase); 28
application services (5 DATABASE, 1 MESSAGING); 43 endpoints; 28 traces; 4
application perspectives (the three applications and All Services); 14 events
(3 incidents, 7 issues, 4 changes); 4 releases; 3 SLOs.

**Turbonomic**: 6 targets (2 Kubernetes, 2 vCenter, Instana, Concert); 1,283
entities: 3 BusinessApplication, 6 BusinessTransaction, 74 Service (46
Kubernetes, 28 discovered by Instana), 4 DatabaseServer, 2
ContainerPlatformCluster, 18 Namespace, 50 WorkloadController, 523
ContainerPod, 525 Container, 36 Image, 15 VirtualMachine, 4 PhysicalMachine,
3 Storage, 20 VirtualVolume; 2,915 supply chain edges; 26 actions (RESIZE,
MOVE, SCALE, SUSPEND, PROVISION) on containers, pods, workload controllers,
VMs and a database server.

**Concert**: 3 applications, 7 versions, 5 environments, 7 deployments, 66
components (with their source repositories and 61 build artifacts, 36 of
them in deployed versions, each of those a Turbonomic Image), 43 CVE findings, 14 exposures, 12 infrastructure
components (2 clusters, 10 hosts), 4 certificates, 12 resilience actions, 7
postures.

`tests/test_itom_estate.py` prints these from the generator, so they can be
checked against a change.

## The hard cases

Each is a defect in ITOM's DAL that UKG must get right.

| # | Hard case | Where |
|---|---|---|
| 1 | Both clusters have a `default` and a `robot-shop` namespace with the same workloads by name; `default` and `robot-shop` both have a workload named `web` | `world.py` `PLATFORM` and `APPS`: robot-shop is deployed to both clusters, `default/web` on both |
| 2 | A namespace of 240 pods (the DAL caps a namespace at 200) | `load-gen` on k3s-main (`LOAD_GEN`); `load-gen` on ocp-east holds 190 more |
| 3 | Over 500 ContainerPods (523) and Containers (525) in Turbonomic (the DAL truncates each type at its limit) | every pod; `turbo_view.py` |
| 4 | A database that Instana also reports as a service with the same id | the mysql database on db-vm-02: its `mySqlDatabase` snapshot id is its service's id (`instana_view.py` `_services`) |
| 5 | Two containers of one pod with the same service label | robot-shop's `dispatch` pods run `dispatch` and `dispatch-worker`, both labelled `service=dispatch`, one Instana service over both (`world.py`) |

`tests/test_itom_estate.py` checks each of them, that every id is unique, and
that every cross-product join key joins.

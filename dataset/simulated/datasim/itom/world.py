# Copyright IBM Corp. 2025, 2026
"""The ITOM estate's one world, before any product looks at it.

    world = build()        # deterministic: the same seed gives the same world

Two Kubernetes clusters (`k3s-main`, `ocp-east`) on vSphere VMs, a few
hypervisors and datastores under them, a standalone estate of database VMs
(`db-vm-*`), and three applications deployed into namespaces on the clusters:
robot-shop, airline and green-airline. estate.py writes this world out as the
records each product would hold: the Kubernetes API's objects, Instana's
snapshots, services, traces and events, Turbonomic's entities, supply chain
and actions, and Concert's applications, versions, deployments and findings.

Nothing here is a product's shape. It is the facts the products agree on: the
uids, the FQDNs, the image digests. Each product view reads them from here, so
a join key is the same value wherever it appears, by construction.

THE HARD CASES (each a defect in ITOM's DAL that UKG must get right)

  1. Both clusters have a `default` and a `robot-shop` namespace, with the same
     workloads, by name, in each.
  2. `load-gen` on k3s-main holds 240 pods (the DAL caps a namespace at 200).
  3. Over 500 pods in all, so over 500 ContainerPods in Turbonomic (the DAL
     truncates each type at its limit).
  4. The mysql database on db-vm-02 is an Instana infrastructure entity and an
     Instana application service with the same id.
  5. robot-shop's dispatch pods run two containers with the same service label.

No real person and no customer: owners are teams, the domain is example.com.
"""

from __future__ import annotations

import hashlib
import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

SEED = 20261011
DOMAIN = "itom-lab.example.com"
REGISTRY = "registry.itom-lab.example.com"
# The world's clock: every timestamp is before this, and the estate does not move.
NOW = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


class Ids:
    """Every identifier the world hands out, from one seeded generator, so a
    rebuild gives the same values in the same order."""

    def __init__(self, seed: int = SEED) -> None:
        self.rng = random.Random(seed)
        self.seen: set[str] = set()

    def _new(self, value: str) -> str:
        if value in self.seen:  # vanishingly unlikely; never hand one out twice
            raise RuntimeError(f"duplicate id {value}")
        self.seen.add(value)
        return value

    def uuid(self) -> str:
        """An RFC-4122 version 4 uuid, as Kubernetes and vSphere give."""
        return self._new(str(uuid.UUID(int=self.rng.getrandbits(128), version=4)))

    def hex(self, n: int) -> str:
        return self._new("".join(self.rng.choice("0123456789abcdef") for _ in range(n)))

    def alnum(self, n: int) -> str:
        """Instana's ids: 22 characters of [A-Za-z0-9_-]."""
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
        return self._new("".join(self.rng.choice(alphabet) for _ in range(n)))

    def oid(self) -> str:
        """A Turbonomic object id: a long decimal number, as a string."""
        return self._new(str(self.rng.randrange(70_000_000_000_000, 79_999_999_999_999)))

    def suffix(self, n: int = 5) -> str:
        """A Kubernetes generated name suffix (pod, ReplicaSet hash)."""
        return "".join(self.rng.choice("bcdfghjklmnpqrstvwxz2456789") for _ in range(n))

    def digest(self, *parts: str) -> str:
        """An image digest. Derived from the image and version, so a version's
        artifact and the containers running it carry the same one."""
        return "sha256:" + hashlib.sha256("/".join(("itom", *parts)).encode()).hexdigest()

    def ago(self, lo_days: float, hi_days: float) -> datetime:
        return NOW - timedelta(seconds=self.rng.randrange(int(lo_days * 86400), int(hi_days * 86400)))


@dataclass
class Hypervisor:
    name: str
    fqdn: str
    uuid: str
    datacenter: str
    cpus: int
    memory_gb: int


@dataclass
class Datastore:
    name: str
    uuid: str
    capacity_gb: int


@dataclass
class Host:
    """A VM: a Kubernetes node or a standalone database VM."""
    name: str
    fqdn: str
    ip: str
    vm_uuid: str          # vSphere's instance uuid: a node's providerID names it
    machine_id: str
    hypervisor: str
    datastore: str
    cpus: int
    memory_gb: int
    os_name: str
    os_version: str
    cluster: str | None = None
    role: str = "worker"
    node_uid: str = ""
    created: datetime = NOW


@dataclass
class Container:
    name: str
    image: str            # repository, without tag or digest
    tag: str
    digest: str
    container_id: str
    service: str          # the service label Instana names it by
    started: datetime = NOW
    restarts: int = 0
    cpu_request_m: int = 100
    mem_request_mi: int = 128


@dataclass
class Pod:
    cluster: str
    namespace: str
    name: str
    uid: str
    node: str
    ip: str
    workload: "Workload"
    owner_kind: str
    owner_name: str
    owner_uid: str
    containers: list[Container]
    created: datetime = NOW
    phase: str = "Running"
    qos: str = "Burstable"


@dataclass
class Workload:
    cluster: str
    namespace: str
    name: str
    kind: str             # Deployment, StatefulSet, DaemonSet
    uid: str
    replicas: int
    app: str | None       # the application it belongs to, if any
    service: str          # its service label
    containers: list[tuple[str, str, str, str]]   # (name, image, tag, service label)
    port: int = 8080
    rs_name: str = ""
    rs_uid: str = ""
    pods: list[Pod] = field(default_factory=list)
    created: datetime = NOW
    ksvc_uid: str = ""    # its Kubernetes Service, when it has one
    pvc: list[tuple[str, str, str, str]] = field(default_factory=list)  # (claim, uid, volume, its uid)


@dataclass
class Database:
    name: str
    engine: str           # mysql, mongodb, postgresql
    version: str
    host: str             # the VM it runs on
    port: int
    app: str


@dataclass
class Cluster:
    name: str
    distro: str           # k3s, openshift
    version: str
    uid: str              # kube-system's uid: what a cluster is known by
    api_server: str
    runtime: str          # containerd, cri-o
    instana_plugin: str   # containerd, crio
    datacenter: str
    nodes: list[Host] = field(default_factory=list)


@dataclass
class AppVersion:
    app: str
    version: str
    created: datetime
    deployed_to: list[tuple[str, str]]   # (cluster, namespace)
    latest: bool = False


@dataclass
class Application:
    name: str
    title: str
    business_unit: str
    owner_team: str
    namespace: str
    services: list[str]
    databases: list[str]
    versions: list[AppVersion] = field(default_factory=list)
    revenue: int = 0
    criticality: int = 3


@dataclass
class World:
    clusters: list[Cluster]
    hypervisors: list[Hypervisor]
    datastores: list[Datastore]
    hosts: list[Host]           # every VM: nodes, then database VMs
    namespaces: dict[tuple[str, str], str]   # (cluster, namespace) -> uid
    workloads: list[Workload]
    databases: list[Database]
    applications: list[Application]
    ids: Ids

    @property
    def pods(self) -> list[Pod]:
        return [p for w in self.workloads for p in w.pods]

    def host(self, name: str) -> Host:
        return next(h for h in self.hosts if h.name == name)

    def cluster(self, name: str) -> Cluster:
        return next(c for c in self.clusters if c.name == name)


# ---------------------------------------------------------------- the estate
APPS: list[dict[str, Any]] = [
    {"name": "robot-shop", "title": "Robot Shop", "bu": "Retail Digital",
     "team": "storefront-team", "revenue": 4_200_000, "criticality": 1,
     # service: (replicas, kind, port)
     "services": {"web": (2, "Deployment", 8080), "cart": (2, "Deployment", 8080),
                  "catalogue": (2, "Deployment", 8080), "user": (2, "Deployment", 8080),
                  "payment": (2, "Deployment", 8080), "shipping": (2, "Deployment", 8080),
                  "ratings": (2, "Deployment", 80), "dispatch": (1, "Deployment", 8080),
                  "redis": (1, "StatefulSet", 6379), "rabbitmq": (1, "StatefulSet", 5672)},
     "databases": [("mongodb", "mongodb", "7.0.14", "db-vm-01", 27017),
                   ("mysql", "mysql", "8.0.39", "db-vm-02", 3306)],
     # version: (deployed to (cluster, namespace), age in days)
     "versions": [("2.0.4", [], 120), ("2.1.0", [("k3s-main", "robot-shop")], 45),
                  ("2.2.0", [("ocp-east", "robot-shop")], 9)]},
    {"name": "airline", "title": "Airline Booking", "bu": "Travel Services",
     "team": "booking-platform-team", "revenue": 7_800_000, "criticality": 1,
     "services": {"airline-ui": (2, "Deployment", 8080), "flight-search": (2, "Deployment", 8080),
                  "booking": (2, "Deployment", 8080), "checkin": (2, "Deployment", 8080),
                  "loyalty": (2, "Deployment", 8080), "pricing": (2, "Deployment", 8080),
                  "notification": (2, "Deployment", 8080),
                  "payment-gateway": (2, "Deployment", 8443)},
     "databases": [("airline-db", "postgresql", "16.4", "db-vm-03", 5432)],
     "versions": [("1.3.2", [], 90), ("1.4.0", [("ocp-east", "airline")], 30)]},
    {"name": "green-airline", "title": "Green Airline", "bu": "Sustainability Programs",
     "team": "green-travel-team", "revenue": 950_000, "criticality": 3,
     "services": {"green-web": (2, "Deployment", 8080), "green-booking": (2, "Deployment", 8080),
                  "carbon-calc": (1, "Deployment", 8080), "green-loyalty": (1, "Deployment", 8080),
                  "green-api": (2, "Deployment", 8080),
                  "green-postgres": (1, "StatefulSet", 5432)},
     "databases": [],
     "versions": [("0.9.1", [], 60), ("1.0.0", [("k3s-main", "green-airline")], 14)]},
]

# Workloads with no application: the platform's own, and the noise.
PLATFORM: list[tuple[str, str, str, int, str, str, int]] = [
    # (namespace, name, kind, replicas (0: one per node), image, tag, port)
    ("kube-system", "coredns", "Deployment", 2, "coredns/coredns", "1.11.3", 53),
    ("kube-system", "metrics-server", "Deployment", 1, "metrics-server/metrics-server", "0.7.2", 10250),
    ("monitoring", "node-exporter", "DaemonSet", 0, "prometheus/node-exporter", "1.8.2", 9100),
    ("instana-agent", "instana-agent", "DaemonSet", 0, "instana/agent", "1.291.0", 42699),
    ("turbonomic", "kubeturbo", "Deployment", 1, "turbonomic/kubeturbo", "8.14.3", 8080),
    # Hard case 1: the same workloads by name in `default` on both clusters,
    # one of them named as robot-shop's front end is.
    ("default", "web", "Deployment", 1, "nginx/nginx", "1.27.2", 80),
    ("default", "debug-shell", "Deployment", 1, "library/busybox", "1.36.1", 0),
]

# Hard cases 2 and 3: a load generator on each cluster, the k3s one over the
# DAL's 200 pods per namespace, and together over 500 pods in the estate.
LOAD_GEN = {"k3s-main": 240, "ocp-east": 190}

CLUSTERS = [
    # name, distro, version, runtime, Instana's container plugin, datacenter, nodes
    ("k3s-main", "k3s", "v1.30.5+k3s1", "containerd", "containerd", "dc-north",
     [("k3s-main-server-01", "control-plane"), ("k3s-main-agent-01", "worker"),
      ("k3s-main-agent-02", "worker"), ("k3s-main-agent-03", "worker"),
      ("k3s-main-agent-04", "worker")]),
    ("ocp-east", "openshift", "v1.29.8+f10c92d", "cri-o", "crio", "dc-east",
     [("ocp-east-master-0", "control-plane"), ("ocp-east-master-1", "control-plane"),
      ("ocp-east-master-2", "control-plane"), ("ocp-east-worker-0", "worker"),
      ("ocp-east-worker-1", "worker"), ("ocp-east-worker-2", "worker")]),
]
DB_VMS = ["db-vm-01", "db-vm-02", "db-vm-03", "db-vm-04"]
HYPERVISORS = [("esxi-north-01", "dc-north"), ("esxi-north-02", "dc-north"),
               ("esxi-east-01", "dc-east"), ("esxi-east-02", "dc-east")]
DATASTORES = [("ds-north-ssd-01", 4096), ("ds-east-ssd-01", 4096), ("ds-shared-nfs-01", 8192)]


def build(seed: int = SEED) -> World:
    ids = Ids(seed)
    rng = ids.rng
    hypervisors = [Hypervisor(n, f"{n}.{DOMAIN}", ids.uuid(), dc, 64, 768) for n, dc in HYPERVISORS]
    datastores = [Datastore(n, ids.uuid(), cap) for n, cap in DATASTORES]
    hosts: list[Host] = []
    clusters: list[Cluster] = []
    ip_next = {"dc-north": [10, 20, 1, 10], "dc-east": [10, 30, 1, 10]}

    def ip(dc: str) -> str:
        parts = ip_next[dc]
        parts[3] += 1
        return ".".join(map(str, parts))

    for name, distro, version, runtime, plugin, dc, nodes in CLUSTERS:
        c = Cluster(name, distro, version, ids.uuid(), f"https://api.{name}.{DOMAIN}:6443",
                    runtime, plugin, dc)
        hvs = [h for h in hypervisors if h.datacenter == dc]
        for i, (node, role) in enumerate(nodes):
            h = Host(node, f"{node}.{DOMAIN}", ip(dc), ids.uuid(), ids.hex(32),
                     hvs[i % len(hvs)].name, datastores[0 if dc == "dc-north" else 1].name,
                     4 if role == "control-plane" else 8, 16 if role == "control-plane" else 32,
                     "Red Hat Enterprise Linux CoreOS" if distro == "openshift" else "Ubuntu",
                     "4.16" if distro == "openshift" else "22.04.5 LTS",
                     cluster=name, role=role, node_uid=ids.uuid(), created=ids.ago(200, 240))
            c.nodes.append(h)
            hosts.append(h)
        clusters.append(c)
    for i, vm in enumerate(DB_VMS):
        hosts.append(Host(vm, f"{vm}.{DOMAIN}", f"10.40.1.{21 + i}", ids.uuid(), ids.hex(32),
                          hypervisors[i % 2].name, datastores[2].name, 8, 64,
                          "Red Hat Enterprise Linux", "9.4", created=ids.ago(300, 400)))

    namespaces: dict[tuple[str, str], str] = {}

    def ns(cluster: str, name: str) -> None:
        if (cluster, name) not in namespaces:
            namespaces[(cluster, name)] = ids.uuid()

    for c in clusters:
        for n in ("default", "kube-system", "kube-public", "monitoring", "instana-agent", "turbonomic"):
            ns(c.name, n)

    applications: list[Application] = []
    for spec in APPS:
        app = Application(spec["name"], spec["title"], spec["bu"], spec["team"], spec["name"],
                          list(spec["services"]), [d[0] for d in spec["databases"]],
                          revenue=spec["revenue"], criticality=spec["criticality"])
        last = len(spec["versions"]) - 1
        for i, (v, where, age) in enumerate(spec["versions"]):
            app.versions.append(AppVersion(app.name, v, NOW - timedelta(days=age), where, i == last))
        applications.append(app)
    databases = [Database(n, e, v, h, p, spec["name"]) for spec in APPS
                 for n, e, v, h, p in spec["databases"]]

    workloads: list[Workload] = []

    def workload(cluster: str, namespace: str, name: str, kind: str, replicas: int,
                 app: str | None, containers: list[tuple[str, str, str, str]], port: int) -> Workload:
        ns(cluster, namespace)
        w = Workload(cluster, namespace, name, kind, ids.uuid(), replicas, app, name, containers,
                     port, created=ids.ago(10, 60))
        if kind == "Deployment":
            w.rs_name, w.rs_uid = f"{name}-{ids.suffix(10)}"[:63], ids.uuid()
        if port:
            w.ksvc_uid = ids.uuid()
        workloads.append(w)
        return w

    def deployed_version(app: Application, cluster: str, namespace: str) -> str:
        return next(v.version for v in app.versions if (cluster, namespace) in v.deployed_to)

    for app in applications:
        spec = next(s for s in APPS if s["name"] == app.name)
        for v in app.versions:
            for cluster, namespace in v.deployed_to:
                for svc, (replicas, kind, port) in spec["services"].items():
                    image = f"{REGISTRY}/{app.name}/{svc}"
                    tag = deployed_version(app, cluster, namespace)
                    containers = [(svc, image, tag, svc)]
                    if app.name == "robot-shop" and svc == "dispatch":
                        # Hard case 5: a second container under the same service label.
                        containers.append(("dispatch-worker", f"{REGISTRY}/robot-shop/dispatch-worker",
                                           tag, "dispatch"))
                    workload(cluster, namespace, svc, kind, replicas, app.name, containers, port)
    for c in clusters:
        for namespace, name, kind, replicas, image, tag, port in PLATFORM:
            n = len(c.nodes) if kind == "DaemonSet" else replicas
            workload(c.name, namespace, name, kind, n, None, [(name, f"{REGISTRY}/{image}", tag, name)], port)
        workload(c.name, "load-gen", "load-driver", "Deployment", LOAD_GEN[c.name], None,
                 [("load-driver", f"{REGISTRY}/tools/load-driver", "3.2.1", "load-driver")], 0)

    # Pods, placed round-robin on the workers (DaemonSets on every node).
    for w in workloads:
        c = next(x for x in clusters if x.name == w.cluster)
        workers = [h for h in c.nodes if h.role == "worker"]
        for i in range(w.replicas):
            if w.kind == "DaemonSet":
                node = c.nodes[i]
                name = f"{w.name}-{ids.suffix(5)}"
                owner = ("DaemonSet", w.name, w.uid)
            elif w.kind == "StatefulSet":
                node = workers[(len(w.name) + i) % len(workers)]
                name = f"{w.name}-{i}"
                owner = ("StatefulSet", w.name, w.uid)
            else:
                node = workers[(len(w.name) * 7 + i) % len(workers)]
                name = f"{w.rs_name}-{ids.suffix(5)}"
                owner = ("ReplicaSet", w.rs_name, w.rs_uid)
            created = w.created + timedelta(minutes=rng.randrange(1, 600))
            containers = []
            for cname, image, tag, svc in w.containers:
                containers.append(Container(
                    cname, image, tag, ids.digest(image, tag), ids.hex(64), svc,
                    started=created + timedelta(seconds=rng.randrange(5, 90)),
                    restarts=rng.choice([0, 0, 0, 0, 1, 2]) if w.namespace != "load-gen" else 0,
                    cpu_request_m=rng.choice([50, 100, 250, 500]),
                    mem_request_mi=rng.choice([64, 128, 256, 512])))
            pod_ip = f"10.{42 if c.name == 'k3s-main' else 128}.{rng.randrange(0, 255)}.{rng.randrange(2, 254)}"
            pod = Pod(w.cluster, w.namespace, name, ids.uuid(), node.name, pod_ip, w, *owner, containers,
                      created=created, qos="Burstable")
            w.pods.append(pod)
        if w.kind == "StatefulSet":
            for p in w.pods:
                w.pvc.append((f"data-{p.name}", ids.uuid(), f"pvc-{ids.uuid()}", ids.uuid()))
    return World(clusters, hypervisors, datastores, hosts, namespaces, workloads, databases,
                 applications, ids)

# Copyright IBM Corp. 2025, 2026
"""The ITOM world as Instana reports it.

Records in the shapes the ITBench decomposer writes for Instana (snapshots,
services, endpoints, traces, events), so the estate API's existing Instana
routes serve them unchanged, plus what only this estate has: application
perspectives, releases and SLOs.

A snapshot record carries, beside the decomposer's fields:

  data       the sensor's data as Instana's snapshot API returns it. A pod's is
             keyed the way a live tenant's is (flat keys, `containers.itemIds`,
             `containers.data.<runtime id>.image`), which is what ITOM's DAL
             reads.
  host       the snapshot id of the host it runs on, as Instana's `host` field
  infraTags  the tags analyze/entities answers with and filters on
  metrics    the metric values analyze/entities answers with
  serviceIds the application services it belongs to

Services are named by their service label, one per name across both clusters,
as Instana's default service rule names them: robot-shop's `web` on k3s-main
and on ocp-east is one service whose snapshots are in both.
"""

from __future__ import annotations

import json
from typing import Any

from world import NOW_MS, Ids, World, iso, ms

# Each application's calls: caller -> callees, the services being world names.
CALLS = {
    "robot-shop": {"web": ["catalogue", "cart", "user", "payment", "shipping", "ratings"],
                   "cart": ["redis", "catalogue"], "catalogue": ["mongodb"],
                   "user": ["mongodb", "redis"], "payment": ["rabbitmq"],
                   "rabbitmq": ["dispatch"], "shipping": ["mysql"], "ratings": ["mysql"]},
    "airline": {"airline-ui": ["flight-search", "booking", "checkin", "loyalty"],
                "flight-search": ["pricing"], "booking": ["payment-gateway", "notification", "airline-db"],
                "checkin": ["airline-db"], "loyalty": ["airline-db"]},
    "green-airline": {"green-web": ["green-api"],
                      "green-api": ["green-booking", "carbon-calc", "green-loyalty"],
                      "green-booking": ["green-postgres"]},
}
ROOTS = {"robot-shop": "web", "airline": "airline-ui", "green-airline": "green-web"}
TECH = {"web": "nodeJsRuntimePlatform", "cart": "nodeJsRuntimePlatform",
        "catalogue": "nodeJsRuntimePlatform", "user": "nodeJsRuntimePlatform",
        "payment": "pythonRuntimePlatform", "shipping": "springbootApplication",
        "ratings": "phpRuntimePlatform", "dispatch": "goRuntimePlatform", "redis": "redis",
        "rabbitmq": "rabbitMq", "mongodb": "mongoDb", "mysql": "mySqlDatabase",
        "airline-db": "postgreSqlDatabase", "green-postgres": "postgreSqlDatabase",
        "load-driver": "pythonRuntimePlatform"}
DB_PLUGIN = {"mysql": "mySqlDatabase", "mongodb": "mongoDb", "postgresql": "postgreSqlDatabase"}
DATABASE_SERVICES = {"redis", "mongodb", "mysql", "airline-db", "green-postgres"}
MESSAGING_SERVICES = {"rabbitmq"}
ENDPOINTS = {"web": ["GET /", "GET /api/catalogue/products", "POST /api/cart/add"],
             "cart": ["GET /cart/{id}", "POST /add/{id}/{sku}"],
             "catalogue": ["GET /products", "GET /product/{sku}"],
             "user": ["POST /login", "GET /history/{id}"], "payment": ["POST /pay/{id}"],
             "shipping": ["GET /calc/{id}", "POST /confirm/{id}"], "ratings": ["GET /api/fetch/{sku}"],
             "dispatch": ["orders process"], "redis": ["GET", "SET"], "rabbitmq": ["orders publish"],
             "mongodb": ["find", "update"], "mysql": ["SELECT", "INSERT"],
             "airline-ui": ["GET /", "GET /search"], "flight-search": ["GET /flights"],
             "booking": ["POST /bookings", "GET /bookings/{id}"], "checkin": ["POST /checkin/{id}"],
             "loyalty": ["GET /members/{id}/points"], "pricing": ["POST /quote"],
             "notification": ["POST /notify"], "payment-gateway": ["POST /charge"],
             "airline-db": ["SELECT", "INSERT", "UPDATE"],
             "green-web": ["GET /"], "green-api": ["GET /api/trips", "POST /api/trips"],
             "green-booking": ["POST /book"], "carbon-calc": ["POST /footprint"],
             "green-loyalty": ["GET /rewards/{id}"], "green-postgres": ["SELECT", "INSERT"],
             "load-driver": ["load cycle"]}


class InstanaView:
    def __init__(self, world: World) -> None:
        self.w = world
        self.ids: Ids = world.ids
        self.snaps: list[dict[str, Any]] = []
        self.by_key: dict[tuple, dict[str, Any]] = {}
        self.services: dict[str, dict[str, Any]] = {}
        self.endpoints: dict[tuple[str, str], dict[str, Any]] = {}
        self.traces: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.applications: list[dict[str, Any]] = []
        self.releases: list[dict[str, Any]] = []
        self.slos: list[dict[str, Any]] = []
        self._build()

    # ------------------------------------------------------------ snapshots
    def _snap(self, key: tuple, plugin: str, label: str, cluster: str, kind: str,
              data: dict[str, Any], *, uid: str = "", namespace: str = "", name: str = "",
              host: str = "", tags: dict[str, str] | None = None,
              metrics: dict[str, float] | None = None) -> dict[str, Any]:
        sid = self.ids.alnum(22)
        tags = {**(tags or {}), f"id.{plugin}": sid}
        doc = {"snapshot_id": sid, "plugin": plugin, "label": label, "cluster": cluster,
               "uid": uid, "kind": kind, "namespace": namespace, "name": name or label,
               "data": data, "host": host, "infraTags": tags, "metrics": metrics or {},
               "tags": [f"{k}={v}" for k, v in sorted((data.get("labels") or {}).items())],
               "serviceIds": []}
        self.snaps.append(doc)
        self.by_key[key] = doc
        return doc

    def _hosts(self) -> None:
        for h in self.w.hosts:
            self._snap(("host", h.name), "host", h.fqdn, h.cluster or "", "Host",
                       {"hostname": h.name, "fqdn": h.fqdn, "systemUuid": h.vm_uuid.upper(),
                        "machineId": h.machine_id, "cpu.count": h.cpus,
                        "memory.total": h.memory_gb * 1024 ** 3, "os.name": h.os_name,
                        "os.version": h.os_version, "os.arch": "amd64",
                        "ipAddresses": [h.ip], "instanceId": h.vm_uuid,
                        "kubernetesNodeName": h.fqdn if h.cluster else None,
                        "zone": next((c.datacenter for c in self.w.clusters if c.name == h.cluster),
                                     "dc-north")},
                       name=h.fqdn, tags={"host.name": h.name, "host.fqdn": h.fqdn, "host.ip": h.ip})

    def _host_sid(self, host: str) -> str:
        return self.by_key[("host", host)]["snapshot_id"]

    def _clusters(self) -> None:
        w = self.w
        for c in w.clusters:
            self._snap(("cluster", c.name), "kubernetesCluster", c.name, c.name, "Cluster",
                       {"name": c.name, "clusterName": c.name, "clusterLabel": c.name,
                        "clusterUuid": c.uid, "distribution": c.distro, "version": c.version,
                        "apiServer": c.api_server},
                       tags={"kubernetes.cluster.name": c.name, "kubernetes.cluster.uuid": c.uid})
            for (cluster, ns), uid in sorted(w.namespaces.items()):
                if cluster != c.name:
                    continue
                uid = c.uid if ns == "kube-system" else uid
                self._snap(("ns", c.name, ns), "kubernetesNamespace", f"{c.name}/{ns}", c.name,
                           "Namespace", {"name": ns, "uid": uid, "clusterName": c.name,
                                         "clusterLabel": c.name, "clusterUuid": c.uid,
                                         "labels": {"kubernetes.io/metadata.name": ns}},
                           uid=uid, name=ns,
                           tags={"kubernetes.namespace.name": ns, "kubernetes.cluster.name": c.name})
            for h in c.nodes:
                self._snap(("node", c.name, h.name), "kubernetesNode", h.fqdn, c.name, "Node",
                           {"name": h.fqdn, "uid": h.node_uid, "clusterName": c.name,
                            "clusterLabel": c.name, "providerID": f"vsphere://{h.vm_uuid}",
                            "hostIp": h.ip, "hostname": h.fqdn, "role": h.role,
                            "capacity.cpu": h.cpus, "capacity.memory": h.memory_gb * 1024 ** 3},
                           uid=h.node_uid, host=self._host_sid(h.name),
                           tags={"kubernetes.cluster.name": c.name, "host.ip": h.ip,
                                 "host.name": h.fqdn, "kubernetes.node.name": h.fqdn})

    def _workloads(self) -> None:
        plugins = {"Deployment": "kubernetesDeployment", "StatefulSet": "kubernetesStatefulSet",
                   "DaemonSet": "kubernetesDaemonSet"}
        for wl in self.w.workloads:
            c = self.w.cluster(wl.cluster)
            plugin = plugins[wl.kind]
            images = [f"{img}:{tag}@{self.ids.digest(img, tag)}" for _n, img, tag, _s in wl.containers]
            applied = {"apiVersion": "apps/v1", "kind": wl.kind,
                       "metadata": {"name": wl.name, "namespace": wl.namespace},
                       "spec": {**({"replicas": wl.replicas} if wl.kind != "DaemonSet" else {}),
                                "template": {"spec": {"containers": [
                                    {"name": n, "image": im} for (n, *_r), im in zip(wl.containers, images)]}}}}
            ready = len(wl.pods)
            kind_l = wl.kind.lower()
            self._snap(("workload", wl.cluster, wl.namespace, wl.name), plugin,
                       f"{wl.namespace}/{wl.name}", wl.cluster, wl.kind,
                       {"name": wl.name, "namespace": wl.namespace, "uid": wl.uid, "clusterName": c.name,
                        "clusterLabel": c.name, "labels": {"app": wl.service},
                        "creationTimestamp": iso(wl.created),
                        "replicas": wl.replicas, "availableReplicas": ready,
                        "annotations": {"deployment.kubernetes.io/revision": "3" if wl.kind == "Deployment" else "1",
                                        "kubectl.kubernetes.io/last-applied-configuration":
                                            json.dumps(applied, separators=(",", ":"))}},
                       uid=wl.uid, namespace=wl.namespace, name=wl.name,
                       tags={"kubernetes.namespace.name": wl.namespace, "kubernetes.cluster.name": c.name,
                             f"kubernetes.{kind_l}.name": wl.name, f"kubernetes.{kind_l}.uid": wl.uid},
                       metrics={"availableReplicas": ready, "desiredReplicas": wl.replicas,
                                "pods.count": ready, "conditions.Ready.False": 0})
            if wl.ksvc_uid:
                self._snap(("ksvc", wl.cluster, wl.namespace, wl.name), "kubernetesService",
                           f"{wl.namespace}/{wl.name}", wl.cluster, "Service",
                           {"name": wl.name, "namespace": wl.namespace, "uid": wl.ksvc_uid,
                            "clusterName": c.name, "clusterLabel": c.name, "selector": {"app": wl.service},
                            "type": "ClusterIP", "ports": [{"port": wl.port, "protocol": "TCP"}],
                            "kubernetes.service.name": wl.name},
                           uid=wl.ksvc_uid, namespace=wl.namespace, name=wl.name,
                           tags={"kubernetes.namespace.name": wl.namespace,
                                 "kubernetes.cluster.name": c.name, "kubernetes.service.name": wl.name})
            for p in wl.pods:
                self._pod(c, wl, p)

    def _pod(self, c, wl, p) -> None:
        runtime = "containerd" if c.runtime == "containerd" else "cri-o"
        host_sid = self._host_sid(p.node)
        data: dict[str, Any] = {
            "name": p.name, "namespace": p.namespace, "uid": p.uid, "phase": p.phase,
            "nodeName": self.w.host(p.node).fqdn, "clusterName": c.name, "clusterLabel": c.name,
            "labels": {"app": wl.service}, "creationTimestamp": iso(p.created),
            "ownerReferences": [{"kind": p.owner_kind, "name": p.owner_name, "uid": p.owner_uid}],
            "containers": [k.name for k in p.containers],
            "kubernetes.namespace.name": p.namespace, "kubernetes.node.name": self.w.host(p.node).fqdn,
            "kubernetes.cluster.name": c.name, "podIp": p.ip, "hostIp": self.w.host(p.node).ip,
            "qosClass": p.qos,
            "requirements.data": {k.name: {"req_cpu": k.cpu_request_m / 1000, "lim_cpu": k.cpu_request_m / 500,
                                           "req_mem": k.mem_request_mi, "lim_mem": k.mem_request_mi * 2}
                                  for k in p.containers},
            "containers.itemIds": [f"{runtime}://{k.container_id}" for k in p.containers],
        }
        if wl.kind == "Deployment":
            data["kubernetes.deployment.name"] = wl.name
        elif wl.kind == "StatefulSet":
            data["kubernetes.statefulset.name"] = wl.name
        else:
            data["kubernetes.daemonset.name"] = wl.name
        for k in p.containers:
            cri = f"{runtime}://{k.container_id}"
            data.update({f"containers.data.{cri}.name": k.name,
                         f"containers.data.{cri}.image": f"{k.image}:{k.tag}",
                         f"containers.data.{cri}.imageId": k.digest,
                         f"containers.data.{cri}.state": "running",
                         f"containers.data.{cri}.containerState": {"running": {"startedAt": iso(k.started)}},
                         f"containers.data.{cri}.ready": True,
                         f"containers.data.{cri}.restartCount": k.restarts})
        restarts = sum(k.restarts for k in p.containers)
        self._snap(("pod", p.uid), "kubernetesPod", f"{p.namespace}/{p.name}", c.name, "Pod", data,
                   uid=p.uid, namespace=p.namespace, name=p.name, host=host_sid,
                   tags={"kubernetes.namespace.name": p.namespace, "kubernetes.pod.phase": p.phase,
                         "kubernetes.pod.name": p.name, "kubernetes.pod.uid": p.uid,
                         "kubernetes.cluster.name": c.name, "kubernetes.node.name": self.w.host(p.node).fqdn},
                   metrics={"restartCount": restarts})
        for k in p.containers:
            self._snap(("container", k.container_id), c.instana_plugin, f"{k.name} ({p.namespace}/{p.name})",
                       c.name, "Container",
                       {"containerId": k.container_id, "name": k.name, "image": f"{k.image}:{k.tag}",
                        "imageId": k.digest, "imageDigest": k.digest, "state": "running",
                        "startedAt": iso(k.started), "restartCount": k.restarts,
                        "labels": {"io.kubernetes.container.name": k.name, "io.kubernetes.pod.name": p.name,
                                   "io.kubernetes.pod.namespace": p.namespace,
                                   "io.kubernetes.pod.uid": p.uid, "app": wl.service,
                                   # The service label: Instana names the container's service by it.
                                   "service": k.service}},
                       namespace=p.namespace, name=k.name, host=host_sid,
                       tags={"kubernetes.namespace.name": p.namespace, "kubernetes.pod.name": p.name,
                             "kubernetes.cluster.name": c.name, "container.name": k.name})

    def _databases(self) -> None:
        for db in self.w.databases:
            h = self.w.host(db.host)
            self._snap(("db", db.name), DB_PLUGIN[db.engine], db.name, "", "Database",
                       {"name": db.name, "engine": db.engine, "version": db.version, "port": db.port,
                        "host": h.fqdn, "hostname": h.name},
                       name=db.name, host=self._host_sid(h.name),
                       tags={"host.name": h.fqdn, "host.fqdn": h.fqdn, "db.name": db.name})

    # ------------------------------------------------------------ services
    def _service(self, name: str, app: str | None, sid_override: str | None = None) -> dict[str, Any]:
        if name in self.services:
            return self.services[name]
        types = ["DATABASE"] if name in DATABASE_SERVICES else (
            ["MESSAGING"] if name in MESSAGING_SERVICES else ["HTTP"])
        s = {"id": sid_override or self.ids.hex(40), "label": name, "cluster": "",
             "namespace": "", "pod_uids": [], "types": types, "technologies": [TECH.get(name, "")],
             "snapshotIds": [], "applications": [app] if app else []}
        self.services[name] = s
        return s

    def _services(self) -> None:
        for wl in self.w.workloads:
            if wl.app is None and wl.name != "load-driver":
                continue
            s = self._service(wl.service, wl.app)
            for p in wl.pods:
                s["pod_uids"].append(p.uid)
                for k in p.containers:
                    # Hard case 5: dispatch-worker carries dispatch's service label,
                    # so both of a dispatch pod's containers are the one service's.
                    snap = self.by_key[("container", k.container_id)]
                    s["snapshotIds"].append(snap["snapshot_id"])
                    snap["serviceIds"].append(s["id"])
        for db in self.w.databases:
            snap = self.by_key[("db", db.name)]
            # Hard case 4: the mysql database's service has the database
            # entity's own id, so one id names an infrastructure entity and a
            # service.
            s = self._service(db.name, db.app, sid_override=snap["snapshot_id"] if db.name == "mysql" else None)
            s["snapshotIds"].append(snap["snapshot_id"])
            snap["serviceIds"].append(s["id"])
        for s in self.services.values():
            s["snapshotIds"] = sorted(set(s["snapshotIds"]))
            s["pod_uids"] = sorted(set(s["pod_uids"]))
            for op in ENDPOINTS.get(s["label"], ["call"]):
                self.endpoints[(s["label"], op)] = {
                    "id": self.ids.alnum(22), "label": op, "serviceId": s["id"], "serviceLabel": s["label"],
                    "cluster": "", "calls": 0, "erroneousCalls": 0,
                    "type": "DATABASE" if s["types"] == ["DATABASE"] else (
                        "MESSAGING" if s["types"] == ["MESSAGING"] else "HTTP"),
                    "technologies": s["technologies"]}

    def _perspectives(self) -> None:
        for app in self.w.applications:
            members = [s["id"] for s in self.services.values() if app.name in s["applications"]]
            self.applications.append({"id": self.ids.alnum(22), "label": app.name, "boundaryScope": "INBOUND",
                                      "entityType": "APPLICATION", "serviceIds": sorted(members),
                                      "app": app.name})
        # Instana's own perspective over every service, which a tenant has.
        self.applications.append({"id": self.ids.alnum(22), "label": "All Services", "boundaryScope": "ALL",
                                  "entityType": "APPLICATION",
                                  "serviceIds": sorted(s["id"] for s in self.services.values()), "app": None})

    # ------------------------------------------------------------ traces
    def _traces(self) -> None:
        rng = self.ids.rng
        base = NOW_MS - 6 * 3600 * 1000
        for app, root in ROOTS.items():
            where = [d for v in next(a for a in self.w.applications if a.name == app).versions
                     for d in v.deployed_to]
            for cluster, ns in where:
                pods = {wl.name: wl.pods for wl in self.w.workloads
                        if wl.cluster == cluster and wl.namespace == ns}
                for n in range(6):
                    start = base + rng.randrange(0, 6 * 3600 * 1000)
                    spans: list[dict[str, Any]] = []
                    self._span(app, root, None, start, spans, pods, rng, error=(n == 5))
                    r = spans[0]
                    self.traces.append({
                        "id": self.ids.hex(16), "cluster": cluster, "label": r["endpoint"]["label"],
                        "startTime": start, "duration": r["duration"],
                        "erroneous": any(s["erroneous"] for s in spans),
                        "service": r["service"], "endpoint": r["endpoint"], "spans": spans})
        # The load generator drives robot-shop's front end on k3s-main.
        lg = next(wl for wl in self.w.workloads if wl.cluster == "k3s-main" and wl.name == "load-driver")
        web = {wl.name: wl.pods for wl in self.w.workloads if wl.cluster == "k3s-main" and wl.namespace == "robot-shop"}
        for n in range(4):
            start = base + rng.randrange(0, 6 * 3600 * 1000)
            spans = []
            s = self.services["load-driver"]
            e = self.endpoints[("load-driver", "load cycle")]
            sid = self.ids.hex(16)
            spans.append({"id": sid, "parentId": "", "kind": "ENTRY", "start": start, "duration": 0.0,
                          "erroneous": False, "service": {"id": s["id"], "label": s["label"]},
                          "endpoint": {"id": e["id"], "label": e["label"]}, "podUid": lg.pods[n].uid})
            e["calls"] += 1
            self._span("robot-shop", "web", sid, start + 2, spans, web, rng, error=False)
            spans[0]["duration"] = round(spans[1]["duration"] + 3.5, 3)
            self.traces.append({"id": self.ids.hex(16), "cluster": "k3s-main", "label": "load cycle",
                                "startTime": start, "duration": spans[0]["duration"], "erroneous": False,
                                "service": spans[0]["service"], "endpoint": spans[0]["endpoint"],
                                "spans": spans})
        self.traces.sort(key=lambda t: (t["startTime"], t["id"]))

    def _span(self, app: str, svc: str, parent: str | None, start: int, spans: list, pods: dict,
              rng, error: bool) -> float:
        s = self.services[svc]
        ops = ENDPOINTS.get(svc, ["call"])
        op = ops[rng.randrange(len(ops))]
        e = self.endpoints[(svc, op)]
        e["calls"] += 1
        sid = self.ids.hex(16)
        me = {"id": sid, "parentId": parent or "", "kind": "ENTRY", "start": start, "duration": 0.0,
              "erroneous": False, "service": {"id": s["id"], "label": s["label"]},
              "endpoint": {"id": e["id"], "label": e["label"]},
              "podUid": pods[svc][rng.randrange(len(pods[svc]))].uid if svc in pods else ""}
        spans.append(me)
        at, total = start + 1, rng.uniform(0.4, 3.0)
        for callee in CALLS[app].get(svc, []):
            took = self._span(app, callee, sid, at, spans, pods, rng, error and callee == CALLS[app][svc][-1])
            at += int(took) + 1
            total += took
        me["duration"] = round(total, 3)
        if error and not CALLS[app].get(svc):
            me["erroneous"] = True
            e["erroneousCalls"] += 1
        return total

    # ------------------------------------------------------------ events
    def _events(self) -> None:
        def event(kind: str, problem: str, severity: int, start: int, end: int, *, snapshot: str = "",
                  entity_type: str = "INFRASTRUCTURE", label: str = "", service: str = "",
                  application: str = "", detail: str = "", cluster: str = "") -> None:
            self.events.append({
                "eventId": self.ids.alnum(22), "type": kind, "state": "open" if end == -1 else "closed",
                "problem": problem, "severity": severity, "detail": detail or problem, "start": start,
                "end": end, "snapshotId": snapshot, "cluster": cluster, "entityType": entity_type,
                "entityLabel": label, "serviceId": service, "applicationId": application, "labels": {}})

        h = 3600 * 1000
        apps = {a["app"]: a for a in self.applications if a["app"]}
        # Incidents: one open per application, one closed.
        event("incident", "Erroneous call rate is too high", 10, NOW_MS - 2 * h, -1,
              entity_type="APPLICATION", label="robot-shop", application=apps["robot-shop"]["id"],
              detail="robot-shop: payment calls failing (12% erroneous)")
        event("incident", "Slow calls", 5, NOW_MS - 30 * h, NOW_MS - 28 * h, entity_type="APPLICATION",
              label="airline", application=apps["airline"]["id"],
              detail="airline: booking latency above 2 s at p90")
        event("incident", "Sudden increase in erroneous calls", 10, NOW_MS - 50 * 60 * 1000, -1,
              entity_type="APPLICATION", label="green-airline", application=apps["green-airline"]["id"],
              detail="green-airline: carbon-calc answering 5xx")
        # Issues on services, as the health lookup reads them.
        for name, sev, start in (("payment", 10, NOW_MS - 2 * h), ("booking", 5, NOW_MS - 4 * h),
                                 ("carbon-calc", 10, NOW_MS - 50 * 60 * 1000), ("mysql", 5, NOW_MS - 3 * h)):
            s = self.services[name]
            event("issue", "Erroneous call rate is too high" if sev == 10 else "Slow calls", sev, start, -1,
                  entity_type="SERVICE", label=name, service=s["id"])
        # Issues on infrastructure.
        node = self.by_key[("node", "k3s-main", "k3s-main-agent-02")]
        event("issue", "Node memory pressure", 5, NOW_MS - 5 * h, -1, snapshot=node["snapshot_id"],
              label=node["label"], cluster="k3s-main")
        crash = next(p for p in self.w.pods if p.cluster == "ocp-east" and p.workload.name == "notification")
        pod = self.by_key[("pod", crash.uid)]
        event("issue", "Pod restarting", 10, NOW_MS - 6 * h, NOW_MS - 5 * h, snapshot=pod["snapshot_id"],
              label=pod["label"], cluster="ocp-east")
        db = self.by_key[("host", "db-vm-02")]
        event("issue", "Disk almost full", 5, NOW_MS - 8 * h, -1, snapshot=db["snapshot_id"],
              label=db["label"])
        # Changes: deployments rolled out, a node joined.
        for app in self.w.applications:
            for v in app.versions:
                for cluster, ns in v.deployed_to:
                    for wl in self.w.workloads:
                        if wl.cluster == cluster and wl.namespace == ns and wl.kind == "Deployment" \
                                and wl.name == ROOTS[app.name]:
                            snap = self.by_key[("workload", cluster, ns, wl.name)]
                            event("change", "Deployment changed", -1, ms(v.created) + 3600_000,
                                  ms(v.created) + 3600_000, snapshot=snap["snapshot_id"],
                                  label=snap["label"], cluster=cluster,
                                  detail=f"{ns}/{wl.name} updated to {app.name} {v.version}")
        self.events.sort(key=lambda e: (e["start"], e["eventId"]))

    def _releases_slos(self) -> None:
        apps = {a["app"]: a for a in self.applications if a["app"]}
        for app in self.w.applications:
            for v in app.versions:
                if not v.deployed_to:
                    continue
                self.releases.append({
                    "id": self.ids.alnum(22), "name": f"{app.name} {v.version}", "start": ms(v.created),
                    "lastUpdated": ms(v.created),
                    "applications": [{"id": apps[app.name]["id"], "name": app.name}],
                    "services": [{"id": self.services[s]["id"], "name": s,
                                  "scopedTo": {"applications": [{"id": apps[app.name]["id"],
                                                                 "name": app.name}]}}
                                 for s in app.services if s in self.services]})
            self.slos.append({
                "id": f"SLO{self.ids.alnum(10)}", "name": f"{app.name} availability",
                "entity": {"type": "application", "applicationId": apps[app.name]["id"],
                           "boundaryScope": "INBOUND", "includeInternal": False, "includeSynthetic": False},
                "indicator": {"type": "timeBased", "blueprint": "availability", "threshold": 0.99,
                              "aggregation": "MEAN"},
                "target": 0.995 if app.criticality == 1 else 0.99,
                "timeWindow": {"type": "rolling", "duration": 7, "durationUnit": "day"},
                "tags": [app.name], "createdDate": "2026-06-01T00:00:00Z",
                "lastUpdated": "2026-09-01T00:00:00Z"})
        self.releases.sort(key=lambda r: (r["start"], r["id"]))

    def _build(self) -> None:
        self._hosts()
        self._clusters()
        self._workloads()
        self._databases()
        self._services()
        self._perspectives()
        self._traces()
        self._events()
        self._releases_slos()
        self.snaps.sort(key=lambda s: s["snapshot_id"])

    # ------------------------------------------------------------ records
    def records(self) -> dict[str, list[dict[str, Any]]]:
        return {
            "instana_snapshots": self.snaps,
            "instana_services": sorted(self.services.values(), key=lambda s: (s["cluster"], s["label"], s["id"])),
            "instana_endpoints": sorted(self.endpoints.values(),
                                        key=lambda e: (e["cluster"], e["serviceId"], e["label"], e["id"])),
            "instana_traces": self.traces,
            "instana_events": self.events,
            "instana_applications": sorted(self.applications, key=lambda a: a["id"]),
            "instana_releases": self.releases,
            "instana_slos": self.slos,
        }

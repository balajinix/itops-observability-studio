# Copyright IBM Corp. 2025, 2026
"""The ITOM world as Turbonomic's market holds it.

Records:

  turbo_targets       TargetApiDTO: a Kubernetes target per cluster (kubeturbo),
                      a vCenter per datacenter, and the Instana and Concert
                      integration targets
  turbo_entities      ServiceEntityApiDTO, every field the API serves, beside
                      `_` (the estate's bookkeeping, never served)
  turbo_supply_edges  consumer -> provider, from which an entity's providers,
                      consumers and supply chain are answered
  turbo_actions       ActionApiDTO

Names follow Turbonomic's: a namespace and a workload controller by their bare
name, a pod `namespace/pod`, a container `namespace/pod/container`, a
Kubernetes Service `Service-namespace/name`, a cluster `Kubernetes-<cluster>`,
an application service discovered by Instana `name[application]`. `vendorIds`
is keyed by the target's displayName: a Kubernetes object's value is its uid,
a VM's its vSphere uuid (and a node's its Node uid), a BusinessApplication's
its Instana application perspective id and its Concert application id.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from world import NOW, World, iso

SEVERITY = ("NORMAL", "MINOR", "MAJOR", "CRITICAL")


class TurboView:
    def __init__(self, world: World, instana, concert_app_ids: dict[str, str],
                 concert_components: list[dict], concert_versions: list[dict]) -> None:
        self.concert_components = concert_components
        self.concert_versions = concert_versions
        self.w = world
        self.ids = world.ids
        self.instana = instana
        self.concert_app_ids = concert_app_ids
        self.targets: dict[str, dict[str, Any]] = {}
        self.entities: list[dict[str, Any]] = []
        self.by_key: dict[tuple, dict[str, Any]] = {}
        self.edges: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []
        self._build()

    # ------------------------------------------------------------ targets
    def _target(self, key: str, display: str, ttype: str, category: str, address: str,
                instance_id: str = "") -> dict[str, Any]:
        t = {"uuid": self.ids.oid(), "displayName": display, "className": "Target", "type": ttype,
             "category": category, "uiCategory": category, "status": "Validated",
             "readonly": False, "isProbeRegistered": True, "discoveryMode": "ACTIVE",
             "lastValidated": iso(NOW),
             "inputFields": [{"name": "address", "displayName": "Address", "value": address,
                              "valueType": "STRING", "isMandatory": True, "isSecret": False},
                             {"name": "targetIdentifier", "displayName": "Target identifier",
                              "value": display, "valueType": "STRING", "isMandatory": False,
                              "isSecret": False}]
             + ([{"name": "instanceId", "displayName": "Instance id", "value": instance_id,
                  "valueType": "STRING", "isMandatory": False, "isSecret": False}] if instance_id else [])}
        self.targets[key] = t
        return t

    def _by(self, key: str) -> dict[str, Any]:
        t = self.targets[key]
        return {"uuid": t["uuid"], "displayName": t["displayName"], "type": t["type"],
                "category": t["category"], "className": "Target", "readonly": False}

    # ------------------------------------------------------------ entities
    def _entity(self, key: tuple, cls: str, display: str, target: str,
                vendor: dict[str, str] | None = None, *, severity: str = "NORMAL",
                state: str = "ACTIVE", env: str = "ONPREM", tags: dict | None = None,
                book: dict | None = None) -> dict[str, Any]:
        e = {"uuid": self.ids.oid(), "displayName": display, "className": cls,
             "environmentType": env, "state": state, "severity": severity,
             "discoveredBy": self._by(target),
             "vendorIds": vendor or {}, "tags": tags or {},
             "priceIndex": round(1 + self.ids.rng.random() * 2, 2),
             "severityBreakdown": {severity: 1}, "_": book or {}}
        self.entities.append(e)
        self.by_key[key] = e
        return e

    def _edge(self, consumer: dict, provider: dict) -> None:
        self.edges.append({"id": f"{consumer['uuid']}-{provider['uuid']}",
                           "consumer": consumer["uuid"], "provider": provider["uuid"]})

    def _build(self) -> None:
        w = self.w
        for dc in sorted({h.datacenter for h in w.hypervisors}):
            self._target(f"vc-{dc}", f"vcenter-{dc.split('-')[1]}.itom-lab.example.com", "vCenter",
                         "Hypervisor", f"vcenter-{dc.split('-')[1]}.itom-lab.example.com")
        for c in w.clusters:
            self._target(f"k8s-{c.name}", f"Kubernetes-{c.name}", "Kubernetes", "Cloud Native",
                         c.api_server, c.uid)
        self._target("instana", "Instana", "Instana", "Applications and Databases",
                     "https://instana.itom-lab.example.com", "itom-lab")
        self._target("concert", "Concert", "Concert", "Applications and Databases",
                     "https://concert.itom-lab.example.com", "0a1b2c3d-itom-lab")
        vc = {h.name: f"vc-{h.datacenter}" for h in w.hypervisors}
        vc_name = {k: self.targets[k]["displayName"] for k in self.targets}
        rng = self.ids.rng

        # Hypervisors and datastores.
        for h in w.hypervisors:
            self._entity(("pm", h.name), "PhysicalMachine", h.fqdn, vc[h.name],
                         {vc_name[vc[h.name]]: f"host-{1000 + w.hypervisors.index(h)}"})
        for d in w.datastores:
            t = "vc-dc-east" if "east" in d.name else "vc-dc-north"
            self._entity(("st", d.name), "Storage", d.name, t, {vc_name[t]: f"datastore-{d.uuid[:8]}"})
        for h in w.hypervisors:
            for d in w.datastores:
                if ("east" in d.name) == (h.datacenter == "dc-east") or "shared" in d.name:
                    self._edge(self.by_key[("pm", h.name)], self.by_key[("st", d.name)])

        # VMs: every node and every database VM, each with its boot disk.
        for host in w.hosts:
            hv = next(x for x in w.hypervisors if x.name == host.hypervisor)
            t_vc = vc[hv.name]
            vendor = {vc_name[t_vc]: host.vm_uuid}
            target = t_vc
            if host.cluster:
                # Kubernetes discovers the node; the vCenter stitches onto it.
                target = f"k8s-{host.cluster}"
                vendor[vc_name[target]] = host.node_uid
            sev = "MINOR" if host.name == "k3s-main-agent-02" else "NORMAL"
            vm = self._entity(("vm", host.name), "VirtualMachine", host.fqdn, target, vendor, severity=sev,
                              book={"fqdn": host.fqdn, "ip": host.ip, "cluster": host.cluster or ""},
                              tags={"fqdn": [host.fqdn]})
            vm["_"]["vm_uuid"] = host.vm_uuid
            disk = self._entity(("vv", f"{host.name}-disk"), "VirtualVolume", f"{host.fqdn}/disk-0", t_vc,
                                {vc_name[t_vc]: f"{host.vm_uuid}:2000"})
            self._edge(vm, self.by_key[("pm", hv.name)])
            self._edge(vm, disk)
            self._edge(disk, self.by_key[("st", host.datastore)])

        # Clusters, namespaces, workloads, pods, containers, Services.
        for c in w.clusters:
            t = f"k8s-{c.name}"
            tn = vc_name[t]
            cl = self._entity(("cluster", c.name), "ContainerPlatformCluster", f"Kubernetes-{c.name}", t,
                              {tn: c.uid}, book={"cluster": c.name})
            for (cluster, ns), uid in sorted(w.namespaces.items()):
                if cluster != c.name:
                    continue
                uid = c.uid if ns == "kube-system" else uid
                n = self._entity(("ns", c.name, ns), "Namespace", ns, t, {tn: uid},
                                 book={"cluster": c.name})
                self._edge(n, cl)
            for wl in w.workloads:
                if wl.cluster != c.name:
                    continue
                ns_e = self.by_key[("ns", c.name, wl.namespace)]
                wc = self._entity(("wc", c.name, wl.namespace, wl.name), "WorkloadController", wl.name, t,
                                  {tn: wl.uid}, tags={"kind": [wl.kind]},
                                  book={"cluster": c.name, "namespace": wl.namespace, "kind": wl.kind})
                self._edge(wc, ns_e)
                for p in wl.pods:
                    pe = self._entity(("pod", p.uid), "ContainerPod", f"{p.namespace}/{p.name}", t, {tn: p.uid},
                                      book={"cluster": c.name, "namespace": p.namespace})
                    self._edge(pe, self.by_key[("vm", p.node)])
                    self._edge(pe, wc)
                    self._edge(pe, ns_e)
                    for k in p.containers:
                        ce = self._entity(("ctr", k.container_id), "Container",
                                          f"{p.namespace}/{p.name}/{k.name}", t, {tn: k.container_id},
                                          book={"cluster": c.name, "image": f"{k.image}:{k.tag}",
                                                "digest": k.digest})
                        self._edge(ce, pe)
                if wl.ksvc_uid:
                    se = self._entity(("ksvc", c.name, wl.namespace, wl.name), "Service",
                                      f"Service-{wl.namespace}/{wl.name}", t, {tn: wl.ksvc_uid},
                                      book={"cluster": c.name})
                    for p in wl.pods:
                        self._edge(se, self.by_key[("pod", p.uid)])
                for claim, claim_uid, volume, _pv in wl.pvc:
                    pod = next(p for p in wl.pods if claim.endswith(p.name))
                    vv = self._entity(("vv", volume), "VirtualVolume", volume, t, {tn: claim_uid},
                                      book={"cluster": c.name, "claim": f"{wl.namespace}/{claim}"})
                    self._edge(self.by_key[("pod", pod.uid)], vv)
                    self._edge(vv, self.by_key[("st", "ds-east-ssd-01" if c.name == "ocp-east"
                                                else "ds-north-ssd-01")])

        # What Instana's integration target discovers: application services,
        # databases, transactions and the business applications.
        inst = self.instana
        apm: dict[str, dict] = {}
        for s in inst.services.values():
            app = s["applications"][0] if s["applications"] else None
            display = f"{s['label']}[{app}]" if app else s["label"]
            apm[s["label"]] = self._entity(("apm", s["label"]), "Service", display, "instana",
                                           {"Instana": s["id"]}, env="HYBRID",
                                           book={"app": app or ""})
            for sid in s["snapshotIds"]:
                snap = next((x for x in inst.snaps if x["snapshot_id"] == sid), None)
                if snap and snap["kind"] == "Container":
                    ctr = next((k for p in w.pods for k in p.containers
                                if inst.by_key.get(("container", k.container_id)) is snap), None)
                    if ctr:
                        self._edge(apm[s["label"]], self.by_key[("ctr", ctr.container_id)])
        for db in w.databases:
            snap = inst.by_key[("db", db.name)]
            de = self._entity(("db", db.name), "DatabaseServer", db.name, "instana",
                              {"Instana": snap["snapshot_id"]},
                              severity="MAJOR" if db.name == "mysql" else "NORMAL",
                              book={"host": db.host, "engine": db.engine})
            self._edge(de, self.by_key[("vm", db.host)])
            self._edge(apm[db.name], de)
        gp = next(wl for wl in w.workloads if wl.name == "green-postgres")
        de = self._entity(("db", "green-postgres"), "DatabaseServer", "green-postgres", "instana",
                          {"Instana": inst.services["green-postgres"]["id"]}, book={"engine": "postgresql"})
        self._edge(de, self.by_key[("pod", gp.pods[0].uid)])
        self._edge(apm["green-postgres"], de)
        roots = {"robot-shop": "web", "airline": "airline-ui", "green-airline": "green-web"}
        persp = {a["app"]: a for a in inst.applications if a["app"]}
        for app in w.applications:
            ba = self._entity(("ba", app.name), "BusinessApplication", app.title, "instana",
                              {"Instana": persp[app.name]["id"], "Concert": self.concert_app_ids[app.name]},
                              env="HYBRID", severity="MAJOR" if app.name == "robot-shop" else "NORMAL",
                              book={"app": app.name})
            root = roots[app.name]
            for (svc, op), ep in sorted(inst.endpoints.items()):
                if svc != root or not op.startswith(("GET", "POST")):
                    continue
                bt = self._entity(("bt", app.name, op), "BusinessTransaction", f"{op} [{app.name}]", "instana",
                                  {"Instana": ep["id"]}, env="HYBRID", book={"app": app.name})
                self._edge(bt, apm[root])
                self._edge(ba, bt)
            for svc in app.services + app.databases:
                if svc in apm:
                    self._edge(ba, apm[svc])
        # The container images Concert's integration target reports: one per
        # build artifact of a deployed version, keyed to its build artifact.
        deployed = {v["id"]: v for v in self.concert_versions if v["deployment_count"]}
        app_of = {v["id"]: v["name"] for v in self.concert_versions}
        running: dict[str, list] = {}
        for p in w.pods:
            for ctr in p.containers:
                running.setdefault(ctr.digest, []).append(ctr)
        for comp in self.concert_components:
            if comp["_"]["version_id"] not in deployed:
                continue
            for art in comp["build_artifacts"]:
                ref = f"{art['build_artifact_instance_name']}:{art['build_artifact_instance_image_tag']}"
                img = self._entity(("image", art["build_artifact_id"]), "Image", ref, "concert",
                                   {"Concert": art["build_artifact_id"]}, env="HYBRID",
                                   book={"app": app_of[comp["_"]["version_id"]],
                                         "digest": art["build_artifact_instance_image_digest"]})
                for ctr in running.get(art["build_artifact_instance_image_digest"], []):
                    self._edge(self.by_key[("ctr", ctr.container_id)], img)
        self._actions(rng)
        self.entities.sort(key=lambda e: e["uuid"])

    # ------------------------------------------------------------ actions
    def _ref(self, e: dict) -> dict[str, Any]:
        return {"uuid": e["uuid"], "displayName": e["displayName"], "className": e["className"],
                "environmentType": e["environmentType"], "discoveredBy": e["discoveredBy"],
                "vendorIds": e["vendorIds"]}

    def _action(self, kind: str, target: dict, details: str, sub: str, severity: str, *,
                reason: list[str], current: dict | None = None, new: dict | None = None,
                values: tuple[str, str, str] | None = None, attribute: str | None = None,
                savings: float = 0.0, investment: float = 0.0, mode: str = "MANUAL",
                hours_ago: int = 3) -> None:
        rng = self.ids.rng
        created = NOW - timedelta(hours=hours_ago, minutes=rng.randrange(60))
        a: dict[str, Any] = {
            "uuid": self.ids.oid(), "displayName": f"ACTION-{kind}", "className": "Action",
            "actionImpactID": int(self.ids.oid()), "marketID": 777777, "actionID": int(self.ids.oid()),
            "createTime": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "updateTime": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "actionType": kind, "actionState": "READY", "actionMode": mode, "details": details,
            "importance": round(rng.uniform(-50, 0), 2) if sub == "Efficiency Improvement" else
            round(rng.uniform(0, 300), 2),
            "target": self._ref(target),
            "risk": {"subCategory": sub, "severity": severity, "importance": 0.0,
                     "reasonCommodities": reason, "description": details,
                     "category": sub},
            "source": "MARKET", "executionCharacteristics": {"disruptiveness": "NON_DISRUPTIVE",
                                                            "reversibility": "REVERSIBLE"},
            "stats": []}
        if current:
            a["currentEntity"] = self._ref(current)
        if new:
            a["newEntity"] = self._ref(new)
        if values:
            a["currentValue"], a["newValue"], a["valueUnits"] = values
        if attribute:
            a["resizeAttribute"] = attribute
        if savings:
            a["stats"].append({"name": "costPrice", "value": round(savings, 4), "units": "$/h",
                               "filters": [{"type": "savingsType", "value": "savings"}]})
            a["stats"].append({"name": "effectiveCost", "value": round(savings, 4), "units": "$/h",
                               "filters": [{"type": "savingsType", "value": "savings"}]})
        if investment:
            a["stats"].append({"name": "effectiveCost", "value": -round(investment, 4), "units": "$/h",
                               "filters": [{"type": "savingsType", "value": "investment"}]})
        self.actions.append(a)

    def _actions(self, rng) -> None:
        w, k = self.w, self.by_key
        # Containers: resize limits up (performance) and requests down (efficiency).
        for svc, cluster, up in (("payment", "k3s-main", True), ("cart", "ocp-east", True),
                                 ("catalogue", "k3s-main", False), ("booking", "ocp-east", True),
                                 ("carbon-calc", "k3s-main", True), ("ratings", "ocp-east", False),
                                 ("dispatch", "k3s-main", False), ("load-driver", "k3s-main", False)):
            wl = next(x for x in w.workloads if x.cluster == cluster and x.name == svc)
            for kname, *_rest in wl.containers:
                ctr = next(c for c in wl.pods[0].containers if c.name == kname)
                target = k[("ctr", ctr.container_id)]
                if up:
                    self._action("RESIZE", target, f"Resize up VMem Limit for Container {target['displayName']} "
                                 f"from {ctr.mem_request_mi * 2} MB to {ctr.mem_request_mi * 4} MB",
                                 "Performance Assurance", "CRITICAL" if svc == "payment" else "MAJOR",
                                 reason=["VMem"], values=(str(ctr.mem_request_mi * 2 * 1024),
                                                          str(ctr.mem_request_mi * 4 * 1024), "KB"),
                                 attribute="LIMIT", investment=0.0021)
                else:
                    self._action("RESIZE", target, f"Resize down VCPU Request for Container {target['displayName']} "
                                 f"from {ctr.cpu_request_m} mCores to {max(10, ctr.cpu_request_m // 2)} mCores",
                                 "Efficiency Improvement", "MINOR", reason=["VCPURequest"],
                                 values=(str(ctr.cpu_request_m), str(max(10, ctr.cpu_request_m // 2)), "mCores"),
                                 attribute="RESERVATION", savings=0.0012)
        # Workload controllers: scale out, and scale the load generator in.
        for svc, cluster in (("web", "k3s-main"), ("flight-search", "ocp-east")):
            wl = next(x for x in w.workloads if x.cluster == cluster and x.name == svc and x.app)
            target = k[("wc", cluster, wl.namespace, wl.name)]
            self._action("PROVISION", target, f"Provision ContainerPod similar to {wl.namespace}/{wl.pods[0].name} "
                         f"in Workload Controller {wl.name}", "Performance Assurance", "MAJOR",
                         reason=["ResponseTime", "Transaction"], investment=0.034)
        lg = next(x for x in w.workloads if x.cluster == "k3s-main" and x.name == "load-driver")
        for p in lg.pods[:6]:
            self._action("SUSPEND", k[("pod", p.uid)], f"Suspend ContainerPod {p.namespace}/{p.name}",
                         "Efficiency Improvement", "MINOR", reason=[], savings=0.0086, mode="RECOMMEND")
        # Pods: move off the node under memory pressure.
        busy = [p for p in w.pods if p.node == "k3s-main-agent-02" and p.namespace in ("robot-shop", "green-airline")]
        for p in busy[:4]:
            self._action("MOVE", k[("pod", p.uid)], f"Move ContainerPod {p.namespace}/{p.name} "
                         f"from k3s-main-agent-02.itom-lab.example.com to k3s-main-agent-04.itom-lab.example.com", "Performance Assurance", "MAJOR",
                         reason=["VMem"], current=k[("vm", "k3s-main-agent-02")],
                         new=k[("vm", "k3s-main-agent-04")])
        # VMs: scale the full database VM, suspend the idle one, move one host.
        self._action("SCALE", k[("vm", "db-vm-02")], "Scale Virtual Machine db-vm-02.itom-lab.example.com from 8 vCPU to 12 vCPU",
                     "Performance Assurance", "CRITICAL", reason=["VCPU"], values=("8", "12", "vCPU"),
                     attribute="CAPACITY", investment=0.21)
        self._action("RESIZE", k[("vm", "db-vm-02")], "Resize up VStorage for Virtual Machine db-vm-02.itom-lab.example.com",
                     "Performance Assurance", "MAJOR", reason=["StorageAmount"], investment=0.02)
        self._action("SUSPEND", k[("vm", "db-vm-04")], "Suspend Virtual Machine db-vm-04.itom-lab.example.com", "Efficiency Improvement",
                     "MINOR", reason=[], savings=0.38, mode="RECOMMEND", hours_ago=26)
        self._action("MOVE", k[("vm", "ocp-east-worker-2")], "Move Virtual Machine ocp-east-worker-2.itom-lab.example.com from "
                     "esxi-east-01.itom-lab.example.com to esxi-east-02.itom-lab.example.com",
                     "Performance Assurance", "MAJOR", reason=["Mem"],
                     current=k[("pm", "esxi-east-01")], new=k[("pm", "esxi-east-02")])
        self._action("RESIZE", k[("db", "mysql")], "Resize up DBMem for Database Server mysql",
                     "Performance Assurance", "MAJOR", reason=["DBMem"], values=("4096", "6144", "MB"),
                     attribute="CAPACITY", investment=0.05)
        self.actions.sort(key=lambda a: a["uuid"])

    # ------------------------------------------------------------ records
    def records(self) -> dict[str, list[dict[str, Any]]]:
        return {"turbo_targets": sorted(self.targets.values(), key=lambda t: t["uuid"]),
                "turbo_entities": self.entities,
                "turbo_supply_edges": sorted(self.edges, key=lambda e: e["id"]),
                "turbo_actions": self.actions}

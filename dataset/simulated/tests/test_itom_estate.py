#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""The ITOM estate holds the world DESIGN asks for, and its products agree on it.

    python3 tests/test_itom_estate.py

WHY

datasim-itom is one world seen through Kubernetes, Instana, Turbonomic and
Concert, so that UKG's cross-product identity has something real to join on,
and five hard cases each break ITOM's DAL in a way UKG must not be broken. A
generator change that drops a hard case, repeats an id or lets a join key
drift between products would still serve well-formed answers, so this pins:

  - the estate is deterministic: two runs give the same records;
  - every id is unique within its product (uids, snapshot ids, Turbonomic
    uuids, Concert ids);
  - the five hard cases are present: the same namespaces and workloads by name
    on both clusters; a namespace of over 200 pods; over 500 ContainerPods; a
    database whose Instana service has the database entity's id; a pod whose
    two containers carry one service label;
  - every cross-product join key joins: a Kubernetes uid in Instana and
    Turbonomic names an object the Kubernetes API serves, and every pod is in
    both; the image digest of every artifact of a deployed Concert version is
    one its containers run, as the Kubernetes API and Instana both report, and
    every application container runs a digest Concert built; a host's FQDN is
    the same in Concert, Instana and Turbonomic, and a node's vSphere uuid is
    its Turbonomic VM's; each Turbonomic BusinessApplication names its Instana
    perspective and its Concert application;
  - no owner is a person: owners and creators are teams or systems.

Prints the counts per product and type (datasim/itom/README.md has them).

Stdlib only.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

import importlib.util

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from testing import Checks  # noqa: E402


def itom_estate():
    """datasim/itom/estate.py, the ITOM estate's generator."""
    spec = importlib.util.spec_from_file_location("itom_estate", ROOT / "datasim/itom/estate.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "datasim/itom"))
    spec.loader.exec_module(mod)
    return mod

t = Checks("ITOM estate")
gen = itom_estate()
R = gen.records()
t.check(json.dumps(R, sort_keys=True) == json.dumps(gen.records(), sort_keys=True),
        "two runs of the generator give different records")

# ------------------------------------------------------------ ids are unique
for table, key in (("k8s_objects", "uid"), ("instana_snapshots", "snapshot_id"), ("instana_services", "id"),
                   ("instana_endpoints", "id"), ("instana_traces", "id"), ("instana_events", "eventId"),
                   ("instana_applications", "id"), ("turbo_entities", "uuid"), ("turbo_actions", "uuid"),
                   ("turbo_targets", "uuid"), ("turbo_supply_edges", "id"), ("concert_applications", "id"),
                   ("concert_versions", "id"), ("concert_environments", "id"), ("concert_deployments", "id"),
                   ("concert_components", "id"), ("concert_cve_findings", "id"), ("concert_exposures", "id"),
                   ("concert_infra_components", "id"), ("concert_certificates", "id"), ("concert_actions", "id"),
                   ("concert_postures", "id")):
    ids = [r[key] for r in R[table]]
    dup = [i for i, n in Counter(ids).items() if n > 1]
    t.check(ids and not dup, f"{table}: {len(ids)} rows, repeated {key}s {dup[:3]}")
uid_kinds = Counter(o["uid"] for o in R["k8s_objects"])
t.check(all(n == 1 for n in uid_kinds.values()), "a Kubernetes uid names two objects")

objs = R["k8s_objects"]
by_kind: dict[str, list[dict]] = {}
for o in objs:
    by_kind.setdefault(o["kind"], []).append(o)
pods = by_kind["Pod"]
snaps = R["instana_snapshots"]
ents = R["turbo_entities"]
cls = Counter(e["className"] for e in ents)

# ------------------------------------------------------------ the hard cases
# 1. the same namespaces and workloads, by name, on both clusters
workloads = {(o["cluster"], o["namespace"], o["name"]) for o in objs if o["kind"] in ("Deployment", "StatefulSet")}
for ns in ("default", "robot-shop"):
    names = {c: {n for cl, nsp, n in workloads if cl == c and nsp == ns} for c in ("k3s-main", "ocp-east")}
    t.check(names["k3s-main"] and names["k3s-main"] == names["ocp-east"],
            f"hard case 1: {ns} does not hold the same workloads on both clusters: {names}")
t.check(("k3s-main", "default", "web") in workloads and ("k3s-main", "robot-shop", "web") in workloads,
        "hard case 1: no workload named web in both default and robot-shop")
# 2. a namespace over the DAL's 200 pods
per_ns = Counter((p["cluster"], p["namespace"]) for p in pods)
t.check(per_ns[("k3s-main", "load-gen")] == 240, f"hard case 2: load-gen holds {per_ns[('k3s-main', 'load-gen')]} pods")
# 3. over 500 ContainerPods
t.check(cls["ContainerPod"] > 500 and cls["ContainerPod"] == len(pods),
        f"hard case 3: {cls['ContainerPod']} ContainerPods for {len(pods)} pods")
# 4. a database that is also a service with the same id
db_snaps = {s["snapshot_id"]: s for s in snaps if s["kind"] == "Database"}
same = [s for s in R["instana_services"] if s["id"] in db_snaps]
t.check(len(same) == 1 and same[0]["types"] == ["DATABASE"] and same[0]["label"] == "mysql",
        f"hard case 4: services sharing a database entity's id: {[s['label'] for s in same]}")
# 5. two containers of one pod with one service label
containers = {s["data"]["containerId"]: s for s in snaps if s["kind"] == "Container"}
two = [p for p in pods if len(p["body"]["spec"]["containers"]) == 2]
labels_ok = []
for p in two:
    ids = [cs["containerID"].split("://", 1)[1] for cs in p["body"]["status"]["containerStatuses"]]
    labels = {containers[i]["data"]["labels"]["service"] for i in ids}
    owner = [s for s in R["instana_services"] if all(containers[i]["snapshot_id"] in s["snapshotIds"] for i in ids)]
    labels_ok.append(len(labels) == 1 and len(owner) == 1)
t.check(two and all(labels_ok), f"hard case 5: {len(two)} pods with two containers, one label and one service: "
                                f"{labels_ok}")

# ------------------------------------------------------------ joins between products
k8s_uids = {o["uid"] for o in objs}
pod_uids = {p["uid"] for p in pods}
inst_uids = {s["uid"] for s in snaps if s["uid"]}
t.check(inst_uids <= k8s_uids, f"Instana names {len(inst_uids - k8s_uids)} uids the Kubernetes API does not serve")
t.check(pod_uids == {s["uid"] for s in snaps if s["plugin"] == "kubernetesPod"},
        "Instana's pods are not the Kubernetes API's pods")
k8s_vendor = {e["className"]: set() for e in ents}
for e in ents:
    if e["discoveredBy"]["type"] == "Kubernetes":
        k8s_vendor[e["className"]] |= {v for k, v in e["vendorIds"].items() if k.startswith("Kubernetes-")}
for c in ("Namespace", "WorkloadController", "ContainerPod", "VirtualMachine", "ContainerPlatformCluster"):
    t.check(k8s_vendor.get(c) and k8s_vendor[c] <= k8s_uids,
            f"Turbonomic {c} vendorIds name {len(k8s_vendor.get(c, set()) - k8s_uids)} uids Kubernetes does not have")
t.check(k8s_vendor["ContainerPod"] == pod_uids, "Turbonomic's ContainerPods are not the Kubernetes API's pods")
t.check(all(e["discoveredBy"]["type"] == "Kubernetes" for e in ents if e["className"] in
            ("Namespace", "WorkloadController", "ContainerPod", "Container", "ContainerPlatformCluster")),
        "a Kubernetes entity in Turbonomic was not discovered by a Kubernetes target")

running_k8s = {cs["imageID"].split("@", 1)[1] for p in pods for cs in p["body"]["status"]["containerStatuses"]}
running_instana = {v for s in snaps if s["plugin"] == "kubernetesPod"
                   for k, v in s["data"].items() if k.endswith(".imageId")}
t.check(running_k8s == running_instana, "Instana and the Kubernetes API disagree on the digests that run")
deployed = {v["id"] for v in R["concert_versions"] if v["deployment_count"]}
built = {a["build_artifact_instance_image_digest"] for c in R["concert_components"]
         if c["_"]["version_id"] in deployed for a in c["build_artifacts"]}
t.check(built and built <= running_k8s, f"{len(built - running_k8s)} digests of deployed Concert versions run nowhere")
app_ns = {("k3s-main", "robot-shop"), ("ocp-east", "robot-shop"), ("ocp-east", "airline"), ("k3s-main", "green-airline")}
app_digests = {cs["imageID"].split("@", 1)[1] for p in pods if (p["cluster"], p["namespace"]) in app_ns
               for cs in p["body"]["status"]["containerStatuses"]}
t.check(app_digests <= built, f"{len(app_digests - built)} application containers run a digest Concert did not build")
findings_on = {f["scan_object_attr2"] for f in R["concert_cve_findings"]}
all_built = {a["build_artifact_instance_image_digest"] for c in R["concert_components"] for a in c["build_artifacts"]}
t.check(findings_on <= all_built, "a CVE finding is on an image no version built")

fqdn_instana = {s["label"] for s in snaps if s["plugin"] == "host"}
fqdn_turbo = {e["displayName"] for e in ents if e["className"] == "VirtualMachine"}
fqdn_concert = {c["name"] for c in R["concert_infra_components"] if c["type"] == "host"}
fqdn_k8s = {n["name"] for n in by_kind["Node"]}
t.check(fqdn_concert and fqdn_concert <= fqdn_instana and fqdn_concert <= fqdn_turbo,
        f"Concert's hosts {sorted(fqdn_concert - fqdn_instana - fqdn_turbo)[:3]} are not Instana's or Turbonomic's")
t.check(fqdn_instana == fqdn_turbo and fqdn_k8s <= fqdn_instana,
        "Instana's hosts, Turbonomic's VMs and the Kubernetes nodes are not named by the same FQDNs")
vm_uuid = {e["displayName"]: {v for k, v in e["vendorIds"].items() if k.startswith("vcenter-")}
           for e in ents if e["className"] == "VirtualMachine"}
t.check(all({n["body"]["spec"]["providerID"].split("://", 1)[1]} == vm_uuid[n["name"]] for n in by_kind["Node"]),
        "a node's providerID is not its Turbonomic VM's vSphere uuid")
persp = {a["id"] for a in R["instana_applications"]}
capps = {a["id"] for a in R["concert_applications"]}
bas = [e for e in ents if e["className"] == "BusinessApplication"]
t.check(len(bas) == 3 and all(e["vendorIds"]["Instana"] in persp and e["vendorIds"]["Concert"] in capps
                              for e in bas),
        "a BusinessApplication does not name its Instana perspective and Concert application")
edges = {(e["consumer"], e["provider"]) for e in R["turbo_supply_edges"]}
uuids = {e["uuid"] for e in ents}
t.check(all(c in uuids and p in uuids for c, p in edges), "a supply chain edge names an entity that is not there")
t.check(all(a["target"]["uuid"] in uuids for a in R["turbo_actions"]), "an action targets an entity that is not there")
types = {a["actionType"] for a in R["turbo_actions"]}
t.check({"RESIZE", "MOVE", "SCALE", "SUSPEND"} <= types, f"the actions are {sorted(types)}")

# ------------------------------------------------------------ no person
owners = {a["created_by"] for a in R["concert_applications"]} | {v["created_by"] for v in R["concert_versions"]} \
    | {d["created_by"] for d in R["concert_deployments"]} | {c["owner"] for c in R["concert_certificates"]}
t.check(all(o.split("@")[0].endswith(("-team", "-pipeline", "-discovery", "-scanner")) for o in owners),
        f"an owner that is not a team or a system: {sorted(owners)}")

counts = {table: len(rows) for table, rows in R.items()}
print("estate:", json.dumps(counts))
print("turbonomic:", json.dumps(dict(sorted(cls.items()))))
print("kubernetes:", json.dumps(dict(sorted(Counter(o["kind"] for o in objs).items()))))
print("instana:", json.dumps(dict(sorted(Counter(s["plugin"] for s in snaps).items()))))
print("events:", json.dumps(dict(Counter(e["type"] for e in R["instana_events"]))))
t.done("the ITOM estate is deterministic, its ids unique, its five hard cases present and its products agree")

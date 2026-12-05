#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""Take ITBench cases apart into the records the products watching them would have.

    python3 datasim/itbench/decompose.py --itbench .data/itbench-lite \\
        --cases 9,16,21,25,33,81,91 --out /tmp/source-records

WHY THIS IS THE ONLY PLACE ITBENCH IS KNOWN

UKG has to learn about the world the way it would at a customer: from products.
ITBench is one experiment's files. So this reads them once and writes what each
product would have reported, and everything downstream reads those products'
APIs. If ITBench ever has to be swapped for another corpus, this file is what
changes, and nothing in UKG does. See the Unified Knowledge Graph's docs/plans/itbench-through-data-sources.md.

WHAT EACH CASE BECOMES

Each case ran on its own Kubernetes cluster, so each becomes one cluster:

    k8s_clusters        the cluster: a neutral name, its nodes
    k8s_objects         every Kubernetes object, as the API would list it
    instana_snapshots   Instana's infrastructure view: the cluster, namespaces,
                        nodes, workloads, pods, services, volumes, and a host
                        per node
    instana_services    Instana's application view, from the spans: services,
    instana_endpoints   their endpoints (one per operation), and every trace
    instana_traces      with its spans, from which UKG derives the calls
    instana_events      the Prometheus alerts, as Instana issues on the entity
                        their labels name
    servicenow_incidents  one ticket per case, opened when the incident was
                        handed over

The records carry the product's own identifiers. Nothing carries an ITBench
case number or incident id.

WHERE EACH COMES FROM

Kubernetes objects come from the object stream ITBench captured
(`k8s_objects_raw`), newest observation per uid. The stream misses some objects
(EndpointSlices, Secrets, ones created outside its window); for those, the full
object metadata ITBench's topology tool read from the same API is used. The
topology tool's graph itself is never used: the relations it held are derived
by UKG from the objects, as they would have to be for any customer.

Services, endpoints and traces come from the raw spans (`otel_traces_raw`), not
the trace snapshots, which are a sample: in six of the seven cases they hold 9
to 30 of the application's 83 operations, the raw spans all 83.

NAMES

kops names a cluster after the account that created it, and that name is
written through the objects (node labels, controller flags, an S3 bucket). The
clusters are renamed after the random token in their API server's address, and
every occurrence of the original name is rewritten. The tokens to rewrite are
read from each case's own kubeconfig at run time, so no name is written here,
and the output is checked to hold none of them.
"""

from __future__ import annotations

import argparse
import ast
import csv
import glob
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

csv.field_size_limit(sys.maxsize)

# Kinds ITBench's topology tool made up. They are not Kubernetes objects and no
# API would return them: a service operation (from traces, served by Instana
# instead), a diff event, a resource version, a port, and the cluster root.
SYNTHETIC_KINDS = {"ServiceOperation", "DIFF_EVENT", "ResourceVersion", "Port", "K8Cluster"}

API_VERSIONS = {
    "Pod": "v1", "Service": "v1", "Namespace": "v1", "Node": "v1", "ConfigMap": "v1",
    "Secret": "v1", "ServiceAccount": "v1", "Endpoints": "v1", "PersistentVolume": "v1",
    "PersistentVolumeClaim": "v1", "LimitRange": "v1", "Event": "v1",
    "Deployment": "apps/v1", "ReplicaSet": "apps/v1", "StatefulSet": "apps/v1",
    "DaemonSet": "apps/v1", "Job": "batch/v1", "CronJob": "batch/v1",
    "EndpointSlice": "discovery.k8s.io/v1", "Ingress": "networking.k8s.io/v1",
    "IngressClass": "networking.k8s.io/v1", "PodDisruptionBudget": "policy/v1",
    "StorageClass": "storage.k8s.io/v1", "VolumeAttachment": "storage.k8s.io/v1",
    "CSIDriver": "storage.k8s.io/v1", "CSINode": "storage.k8s.io/v1",
    "StressChaos": "chaos-mesh.org/v1alpha1", "NetworkChaos": "chaos-mesh.org/v1alpha1",
    "Schedule": "chaos-mesh.org/v1alpha1",
}

# Instana's Kubernetes sensor and host agent: which objects it reports, and the
# plugin it reports them under. Everything else is the cluster's alone.
INSTANA_PLUGINS = {
    "Namespace": "kubernetesNamespace", "Node": "kubernetesNode",
    "Deployment": "kubernetesDeployment", "StatefulSet": "kubernetesStatefulSet",
    "DaemonSet": "kubernetesDaemonSet", "Job": "kubernetesJob", "Pod": "kubernetesPod",
    "Service": "kubernetesService", "PersistentVolume": "kubernetesPersistentVolume",
    "PersistentVolumeClaim": "kubernetesPersistentVolumeClaim",
}


def _hid(*parts: str, n: int = 16) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:n]


def _ts(text: str) -> datetime:
    """ITBench writes times three ways; return an aware UTC datetime."""
    t = text.strip().replace("Z", "")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H-%M-%S.%f",
                "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H%M%S.%f"):
        try:
            return datetime.strptime(t[:26] if "." in t else t, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"unrecognised time {text!r}")


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


# --------------------------------------------------------------- identity
class Identity:
    """One case's cluster name, and the account-derived names to rewrite."""

    def __init__(self, case_dir: Path) -> None:
        text = (case_dir / "kubeconfig").read_text(encoding="utf-8")
        server = re.search(r"server:\s*(\S+)", text)
        token = re.search(r"--([a-z0-9]{6})-[0-9a-f]+\.elb\.", server.group(1)) if server else None
        if not token:
            raise SystemExit(f"{case_dir}: no API server token in the kubeconfig")
        self.cluster = f"cluster-{token.group(1)}"
        self.domain = f"{self.cluster}.k8s.local"
        kops = re.search(r"name:\s*(\S+\.k8s\.local)", text)
        self.rewrites: list[tuple[str, str]] = []
        if kops:
            original = kops.group(1)                              # x.k8s.local
            stem = original[: -len(".k8s.local")]
            self.rewrites += [(original, self.domain),
                              (stem.replace(".", "-") + "-k8s-local", self.cluster + "-k8s-local"),
                              (stem, self.cluster)]
            # The account name inside the kops name also prefixes an S3 bucket
            # that names its owner in full. Rewrite the whole bucket, whatever
            # follows the account name.
            m = re.match(r"awx-exp-runner-([a-z]+)-runner-\d+-aws$", stem)
            if m:
                self.account = m.group(1)
                self.rewrites.append((re.compile(re.escape(self.account) + r"-[a-z]+(?=/)"),
                                      "etcd-backups"))
                self.rewrites.append((re.compile(r"\b" + re.escape(self.account) + r"\b"),
                                      "account"))
            else:
                self.account = ""
        else:
            self.account = ""

    def scrub(self, text: str) -> str:
        for old, new in self.rewrites:
            text = old.sub(new, text) if isinstance(old, re.Pattern) else text.replace(old, new)
        return text

    def leaked(self, text: str) -> bool:
        return bool(self.account) and self.account in text


# --------------------------------------------------------------- Kubernetes
def _stream_objects(path: Path) -> tuple[dict[str, tuple[datetime, dict]], int]:
    """Newest observation per uid from the captured object stream, and how many
    rows could not be read. A row skipped without a count is an object missing
    from the cluster with nothing to say so."""
    newest: dict[str, tuple[datetime, dict]] = {}
    skipped = 0
    if not path.exists():
        return newest, skipped
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            try:
                doc = json.loads(row["Body"])
            except (ValueError, KeyError, TypeError):
                skipped += 1
                continue
            obj = doc.get("object", doc)
            uid = (obj.get("metadata") or {}).get("uid")
            if not uid or not obj.get("kind"):
                continue
            seen = _ts(row["Timestamp"])
            if uid not in newest or seen >= newest[uid][0]:
                newest[uid] = (seen, obj)
    return newest, skipped


# Maps whose keys are the user's (labels, a selector, a ConfigMap's data), so
# never renamed: `app_tier` is a label key, not a field.
_USER_MAPS = {"labels", "annotations", "data", "binary_data", "string_data", "selector",
              "match_labels", "node_selector", "capacity", "allocatable", "limits", "requests",
              "parameters", "volume_attributes"}
_SNAKE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")


def _camel(key: str) -> str:
    head, *rest = key.split("_")
    return head + "".join(w[:1].upper() + w[1:] for w in rest)


def api_json(value: Any, user_map: bool = False) -> Any:
    """An object as the API serves it, from the Kubernetes Python client's dict.

    The topology tool dumped some objects with the client's `to_dict()`:
    snake_case attribute names (`owner_references`, `secret_name`) and an empty
    `{}` for every unset field. The API, which is what this stands in for,
    serves camelCase and omits what is unset, and every reader of a real
    cluster depends on that. A user's keys are left alone.
    """
    if isinstance(value, list):
        return [api_json(v) for v in value]
    if not isinstance(value, dict):
        return value
    out: dict[str, Any] = {}
    for k, v in value.items():
        if v == {} or v is None:
            continue                     # the client's placeholder for an unset field
        name = k if user_map or not _SNAKE.match(k) else _camel(k)
        conv = api_json(v, user_map=not user_map and k in _USER_MAPS and isinstance(v, dict)
                        and all(not isinstance(x, (dict, list)) for x in v.values()))
        if name == k:
            out[name] = conv             # a field present in both spellings keeps the API's
        else:
            out.setdefault(name, conv)
    return out


def _client_dump(obj: dict) -> bool:
    md = obj.get("metadata") or {}
    return any(k in md for k in ("creation_timestamp", "owner_references", "resource_version"))


def _topology_objects(case_dir: Path) -> dict[str, tuple[datetime, dict]]:
    """Objects as ITBench's topology tool read them from the API, newest per uid.

    Only the object fields are kept (its full_config, kind and version). The
    tool's own ids and edges are not.
    """
    out: dict[str, tuple[datetime, dict]] = {}
    for path in sorted(case_dir.glob("topology_information/*__nodes__*.json")):
        taken = _ts(path.stem.split("__")[-1])
        for node in json.loads(path.read_text(encoding="utf-8")):
            a = node.get("attributes") or {}
            kind, uid = a.get("kind"), a.get("uid")
            if not uid or kind in SYNTHETIC_KINDS:
                continue
            try:
                full = json.loads(a.get("full_config") or "{}")
            except ValueError:
                full = {}
            if _client_dump(full):
                full = api_json(full)

            def field(name: str) -> Any:
                try:
                    return json.loads(a.get(name) or "{}")
                except ValueError:
                    return {}
            obj = dict(full)
            obj.setdefault("metadata", {})
            md = obj["metadata"]
            md.setdefault("name", a.get("name"))
            if a.get("namespace"):
                md.setdefault("namespace", a.get("namespace"))
            md.setdefault("uid", uid)
            if a.get("resourceVersion"):
                md.setdefault("resourceVersion", str(a.get("resourceVersion")))
            md.setdefault("labels", field("labels") or {})
            if field("owner_refs"):
                md.setdefault("ownerReferences", field("owner_refs"))
            for part in ("spec", "status"):
                if field(part) and part not in obj:
                    obj[part] = field(part)
            obj["kind"] = kind
            obj.setdefault("apiVersion", API_VERSIONS.get(kind, a.get("group") or "v1"))
            if uid not in out or taken >= out[uid][0]:
                out[uid] = (taken, obj)
    return out


def kubernetes(case_dir: Path, ident: Identity) -> tuple[list[dict], int]:
    stream, skipped = _stream_objects(case_dir / "observability_information_from_clickhouse" /
                                      "k8s_objects_raw.tsv")
    topo = _topology_objects(case_dir)
    records = []
    for uid in sorted(set(stream) | set(topo)):
        seen, obj = stream.get(uid) or topo[uid]
        source = "watch" if uid in stream else "list"
        obj = json.loads(ident.scrub(json.dumps(obj)))
        obj.setdefault("apiVersion", API_VERSIONS.get(obj.get("kind"), "v1"))
        md = obj.get("metadata") or {}
        records.append({
            "cluster": ident.cluster, "kind": obj["kind"], "api_version": obj["apiVersion"],
            "namespace": md.get("namespace") or "", "name": md.get("name") or "",
            "uid": uid, "resource_version": str(md.get("resourceVersion") or ""),
            "observed_at": _iso(seen), "observed_by": source, "body": obj,
        })
    return records, skipped


# --------------------------------------------------------------- Instana infra
def instana_infrastructure(objects: list[dict], ident: Identity) -> list[dict]:
    """What Instana's Kubernetes sensor and host agents would report."""
    def sid(*parts: str) -> str:
        return _hid("instana", ident.cluster, *parts, n=22)

    out = [{
        "snapshot_id": sid("cluster"), "plugin": "kubernetesCluster", "label": ident.domain,
        "cluster": ident.cluster, "uid": "", "kind": "Cluster", "namespace": "", "name": ident.domain,
        "data": {"name": ident.domain, "clusterName": ident.domain}, "tags": [],
    }]
    for rec in objects:
        plugin = INSTANA_PLUGINS.get(rec["kind"])
        if not plugin:
            continue
        b = rec["body"]
        md = b.get("metadata") or {}
        spec = b.get("spec") or {}
        data = {"name": rec["name"], "namespace": rec["namespace"], "uid": rec["uid"],
                "clusterName": ident.domain, "labels": md.get("labels") or {},
                "creationTimestamp": md.get("creationTimestamp")}
        if rec["kind"] == "Pod":
            data.update(nodeName=spec.get("nodeName"), phase=(b.get("status") or {}).get("phase"),
                        ownerReferences=md.get("ownerReferences") or [],
                        containers=[c.get("name") for c in spec.get("containers") or []])
        elif rec["kind"] == "Service":
            data.update(selector=spec.get("selector") or {}, clusterIP=spec.get("clusterIP"),
                        type=spec.get("type"),
                        ports=[{"port": p.get("port"), "protocol": p.get("protocol"),
                                "name": p.get("name")} for p in spec.get("ports") or []])
        elif rec["kind"] in ("Deployment", "StatefulSet", "DaemonSet"):
            data.update(replicas=spec.get("replicas"),
                        selector=(spec.get("selector") or {}).get("matchLabels") or {})
        elif rec["kind"] == "PersistentVolumeClaim":
            data.update(volumeName=spec.get("volumeName"),
                        storageClassName=spec.get("storageClassName"))
        elif rec["kind"] == "Node":
            # The sensor reads the Node object, provider id included: the one
            # key a node shares with its host agent and with the cloud.
            data.update(providerID=spec.get("providerID"))
        out.append({"snapshot_id": sid(rec["kind"], rec["uid"]), "plugin": plugin,
                    "label": f"{rec['namespace']}/{rec['name']}" if rec["namespace"] else rec["name"],
                    "cluster": ident.cluster, "uid": rec["uid"], "kind": rec["kind"],
                    "namespace": rec["namespace"], "name": rec["name"], "data": data,
                    "tags": [f"{k}={v}" for k, v in sorted((md.get("labels") or {}).items())]})
        if rec["kind"] == "Node":
            addresses = {a.get("type"): a.get("address")
                         for a in (b.get("status") or {}).get("addresses") or []}
            provider = spec.get("providerID") or ""
            out.append({"snapshot_id": sid("host", rec["uid"]), "plugin": "host",
                        "label": addresses.get("Hostname") or rec["name"],
                        "cluster": ident.cluster, "uid": "", "kind": "Host", "namespace": "",
                        "name": addresses.get("Hostname") or rec["name"],
                        "data": {"hostname": addresses.get("Hostname") or rec["name"],
                                 "internalIp": addresses.get("InternalIP"),
                                 "instanceId": provider.rsplit("/", 1)[-1] if provider else rec["name"],
                                 "kubernetesNodeName": rec["name"]},
                        "tags": []})
    return out


# --------------------------------------------------------------- Instana application
def _resource(text: str) -> dict:
    try:
        value = ast.literal_eval(text) if text else {}
    except (ValueError, SyntaxError):
        return {}
    return value if isinstance(value, dict) else {}


def instana_application(case_dir: Path, ident: Identity) -> tuple[list, list, list]:
    """Services, endpoints and traces from the raw spans, as Instana serves them.

    An Instana service is a service name within this cluster: the same
    application deployed to seven clusters is seven services, as a service
    rule on the cluster name makes it. An endpoint is one operation of a
    service. Calls between endpoints are not aggregated here: Instana's
    aggregated views attribute calls its own way, and the trace is the raw
    record, so each trace is served with its spans and UKG derives the calls.
    """
    path = case_dir / "observability_information_from_clickhouse" / "otel_traces_raw.tsv"
    spans: dict[str, dict] = {}
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            if not row.get("ServiceName"):
                continue
            res = _resource(row.get("ResourceAttributes", ""))
            spans[row["SpanId"]] = {
                "id": row["SpanId"], "traceId": row["TraceId"], "parentId": row.get("ParentSpanId") or "",
                "service": row["ServiceName"], "endpoint": row["SpanName"], "kind": row.get("SpanKind", ""),
                "start": _ts(row["Timestamp"]), "durationNs": int(row.get("Duration") or 0),
                "erroneous": row.get("StatusCode") == "Error",
                "podUid": res.get("k8s.pod.uid", ""), "namespace": res.get("k8s.namespace.name", "")}

    def svc_id(service: str) -> str:
        return _hid("instana-service", ident.cluster, service, n=40)

    def ep_id(service: str, op: str) -> str:
        return _hid("instana-endpoint", ident.cluster, service, op, n=40)

    services: dict[str, dict] = {}
    endpoints: dict[tuple, dict] = {}
    traces: dict[str, list] = defaultdict(list)
    for sp in spans.values():
        svc, op, at = sp["service"], sp["endpoint"], sp["start"]
        s = services.setdefault(svc, {"id": svc_id(svc), "label": svc, "cluster": ident.cluster,
                                       "namespace": sp["namespace"], "pod_uids": set(),
                                       "first_seen": at, "last_seen": at})
        if sp["podUid"]:
            s["pod_uids"].add(sp["podUid"])
        s["first_seen"], s["last_seen"] = min(s["first_seen"], at), max(s["last_seen"], at)
        e = endpoints.setdefault((svc, op), {"id": ep_id(svc, op), "label": op, "serviceId": svc_id(svc),
                                             "serviceLabel": svc, "cluster": ident.cluster,
                                             "calls": 0, "erroneousCalls": 0})
        e["calls"] += 1
        e["erroneousCalls"] += int(sp["erroneous"])
        traces[sp["traceId"]].append(sp)

    out_traces = []
    for trace_id, members in traces.items():
        members.sort(key=lambda m: m["start"])
        ids = {m["id"] for m in members}
        root = next((m for m in members if not m["parentId"] or m["parentId"] not in ids), members[0])
        out_traces.append({
            "id": trace_id, "cluster": ident.cluster, "label": root["endpoint"],
            "startTime": _ms(members[0]["start"]),
            "duration": round(root["durationNs"] / 1e6, 3),
            "erroneous": any(m["erroneous"] for m in members),
            "service": {"id": svc_id(root["service"]), "label": root["service"]},
            "endpoint": {"id": ep_id(root["service"], root["endpoint"]), "label": root["endpoint"]},
            "spans": [{"id": m["id"], "parentId": m["parentId"], "kind": m["kind"],
                       "start": _ms(m["start"]), "duration": round(m["durationNs"] / 1e6, 3),
                       "erroneous": m["erroneous"],
                       "service": {"id": svc_id(m["service"]), "label": m["service"]},
                       "endpoint": {"id": ep_id(m["service"], m["endpoint"]), "label": m["endpoint"]},
                       "podUid": m["podUid"]} for m in members],
        })

    def finish(d: dict) -> dict:
        d = dict(d)
        for k in ("first_seen", "last_seen"):
            if k in d:
                d[k] = _iso(d[k])
        if "pod_uids" in d:
            d["pod_uids"] = sorted(d["pod_uids"])
        return d
    return ([finish(s) for s in services.values()], [finish(e) for e in endpoints.values()],
            sorted(out_traces, key=lambda t: (t["startTime"], t["id"])))


# --------------------------------------------------------------- Instana events
def instana_events(case_dir: Path, ident: Identity, snapshots: list[dict]) -> list[dict]:
    """Prometheus alerts as Instana issues, on the entity their labels name."""
    by_name = {(s["kind"], s["namespace"], s["name"]): s["snapshot_id"] for s in snapshots}
    cluster_sid = next(s["snapshot_id"] for s in snapshots if s["plugin"] == "kubernetesCluster")
    seen: dict[str, dict] = {}
    for path in sorted(case_dir.glob("alerts/alerts_at_*.json")):
        at = _ts(path.stem[len("alerts_at_"):])
        for alert in json.loads(path.read_text(encoding="utf-8")):
            labels = alert.get("labels") or {}
            key = json.dumps(labels, sort_keys=True)
            ns = labels.get("namespace", "")
            entity = (by_name.get(("Pod", ns, labels.get("pod", ""))) or
                      by_name.get(("Service", ns, labels.get("service_name", labels.get("service", "")))) or
                      by_name.get(("Namespace", "", ns)) or cluster_sid)
            ev = seen.get(key)
            if ev is None:
                ev = seen[key] = {
                    "eventId": _hid("instana-event", ident.cluster, key, n=22),
                    "type": "issue", "state": "open", "problem": labels.get("alertname", ""),
                    "severity": 10 if labels.get("severity") == "critical" else 5,
                    "detail": ident.scrub((alert.get("annotations") or {}).get("description")
                                          or (alert.get("annotations") or {}).get("summary") or ""),
                    "start": _ms(_ts(alert["activeAt"])) if alert.get("activeAt") else _ms(at),
                    "end": -1, "last_seen": _ms(at), "snapshotId": entity,
                    "cluster": ident.cluster, "labels": json.loads(ident.scrub(json.dumps(labels))),
                }
            ev["last_seen"] = max(ev["last_seen"], _ms(at))
    last = max((e["last_seen"] for e in seen.values()), default=0)
    for ev in seen.values():
        # An alert missing from the last snapshot had resolved by then.
        if ev["last_seen"] < last:
            ev["state"], ev["end"] = "closed", ev["last_seen"]
    return sorted(seen.values(), key=lambda e: (e["start"], e["eventId"]))


# --------------------------------------------------------------- ServiceNow
def servicenow_incident(case_dir: Path, ident: Identity, events: list[dict], number: int) -> dict:
    """One ticket per case, opened when the incident was handed over."""
    opened = _ts((case_dir / "handing_over_to_agent.txt").read_text().strip())
    firing = [e for e in events if e["start"] <= _ms(opened) and
              (e["end"] == -1 or e["end"] >= _ms(opened)) and e["labels"].get("namespace") == "otel-demo"]
    names = sorted({e["problem"] for e in firing}) or sorted({e["problem"] for e in events})[:3]
    stamp = opened.strftime("%Y-%m-%d %H:%M:%S")
    return {
        "sys_id": _hid("servicenow-incident", ident.cluster, n=32),
        "number": f"INC{number:07d}",
        "short_description": f"otel-demo degraded on {ident.domain}: {', '.join(names[:3])}",
        "description": "Alerts firing at handover: " + "; ".join(names),
        "state": "2", "priority": "2", "impact": "2", "urgency": "2",
        "category": "software", "opened_at": stamp, "sys_created_on": stamp,
        "sys_updated_on": stamp, "u_cluster": ident.domain,
        "correlation_id": firing[0]["eventId"] if firing else "",
        "correlation_display": "Instana",
    }


# --------------------------------------------------------------- driver
TABLES = ("k8s_clusters", "k8s_objects", "instana_snapshots", "instana_services",
          "instana_endpoints", "instana_traces", "instana_events", "servicenow_incidents")


def decompose(itbench: Path, cases: Iterable[int], out: Path, log=print) -> dict[str, int]:
    out.mkdir(parents=True, exist_ok=True)
    files = {t: (out / f"{t}.jsonl").open("w", encoding="utf-8") for t in TABLES}
    counts: dict[str, int] = defaultdict(int)
    idents: list[Identity] = []

    def write(table: str, rows: Iterable[dict]) -> None:
        for r in rows:
            files[table].write(json.dumps(r, sort_keys=True) + "\n")
            counts[table] += 1

    try:
        for n, case in enumerate(cases, start=1):
            case_dir = itbench / str(case) / "1"
            ident = Identity(case_dir)
            idents.append(ident)
            objects, skipped = kubernetes(case_dir, ident)
            counts["unreadable_stream_rows"] += skipped
            snaps = instana_infrastructure(objects, ident)
            services, endpoints, traces = instana_application(case_dir, ident)
            events = instana_events(case_dir, ident, snaps)
            nodes = sorted(o["name"] for o in objects if o["kind"] == "Node")
            write("k8s_clusters", [{"cluster": ident.cluster, "domain": ident.domain,
                                    "nodes": nodes, "objects": len(objects)}])
            write("k8s_objects", objects)
            write("instana_snapshots", snaps)
            write("instana_services", services)
            write("instana_endpoints", endpoints)
            write("instana_traces", traces)
            write("instana_events", events)
            write("servicenow_incidents", [servicenow_incident(case_dir, ident, events, 31000 + n)])
            log(f"{ident.cluster}: {len(objects)} objects, {len(snaps)} Instana snapshots, "
                f"{len(services)} services, {len(endpoints)} endpoints, {len(traces)} traces, "
                f"{len(events)} events" + (f", {skipped} unreadable stream rows" if skipped else ""))
    finally:
        for f in files.values():
            f.close()

    # No name the clusters were created under may leave this function.
    for table in TABLES:
        text = (out / f"{table}.jsonl").read_text(encoding="utf-8")
        leaked = [i.cluster for i in idents if i.leaked(text)]
        if leaked:
            raise SystemExit(f"{table}: an account name survived the rewrite ({leaked})")
    return dict(counts)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--itbench", required=True)
    ap.add_argument("--cases", default="9,16,21,25,33,81,91")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    counts = decompose(Path(args.itbench), [int(c) for c in args.cases.split(",")], Path(args.out))
    print(json.dumps(counts, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

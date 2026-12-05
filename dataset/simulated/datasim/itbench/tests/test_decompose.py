#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""The decomposer's rules, on a made-up case small enough to read.

    python3 datasim/itbench/tests/test_decompose.py

The real corpus is 12 GB and not in the repository; UKG's ukg/compare/coverage.py
checks the decomposition of that against the ground truth. This pins the rules
on a case written here, file by file, in the corpus's own layout.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import decompose  # noqa: E402
from fixture_case import ACCOUNT, write_case  # noqa: E402

FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'}  {name}{'' if cond else '  ' + detail}")
    if not cond:
        FAILURES.append(name)


work = Path(tempfile.mkdtemp(prefix="itbench-decompose-"))
out = work / "out"
counts = decompose.decompose(write_case(work / "corpus"), [7], out, log=lambda m: None)


def rows(table):
    return [json.loads(line) for line in (out / f"{table}.jsonl").read_text().splitlines()]


print("cluster identity")
cluster = rows("k8s_clusters")[0]
check("named after the API server's token, not the account", cluster["cluster"] == "cluster-zz9yy8",
      cluster["cluster"])
check("the account name appears nowhere in the output",
      not any(ACCOUNT in (out / f"{t}.jsonl").read_text() for t in decompose.TABLES))
node = next(o for o in rows("k8s_objects") if o["kind"] == "Node")
check("the kops cluster name is rewritten inside objects",
      node["body"]["metadata"]["labels"]["kops.k8s.io/cluster"] == "cluster-zz9yy8.k8s.local")
secret = next(o for o in rows("k8s_objects") if o["kind"] == "Secret")
check("a bucket named after its owner is rewritten", "s3://etcd-backups/backups" in json.dumps(secret["body"]),
      json.dumps(secret["body"]))

check("every stream row was readable", counts.get("unreadable_stream_rows", 0) == 0,
      str(counts.get("unreadable_stream_rows")))

print("\nKubernetes objects")
objs = {o["uid"]: o for o in rows("k8s_objects")}
check("the newest observation of an object wins", objs["u-pod"]["body"]["spec"]["nodeName"] == "i-node1")
check("an object the stream missed comes from what the topology tool read",
      objs.get("u-slice", {}).get("observed_by") == "list" and
      objs["u-slice"]["body"]["metadata"]["labels"] == {"kubernetes.io/service-name": "cart"})
dump = objs["u-dump"]["body"]
check("an object the topology tool dumped from the Python client is served as the API serves it",
      dump["metadata"]["ownerReferences"] == [{"apiVersion": "apps/v1", "kind": "ReplicaSet",
                                                "name": "metrics-rs"}]
      and dump["spec"]["nodeName"] == "i-node1"
      and dump["spec"]["volumes"] == [{"name": "certs", "secret": {"secretName": "metrics", "defaultMode": 420}}]
      and "deletionTimestamp" not in dump["metadata"], json.dumps(dump))
check("a user's label keys are not renamed", dump["metadata"]["labels"] == {"app_tier": "metrics"},
      str(dump["metadata"]["labels"]))
check("kinds the topology tool made up are not served",
      not any(o["kind"] in decompose.SYNTHETIC_KINDS for o in objs.values()))

print("\nInstana")
snaps = rows("instana_snapshots")
plugins = {s["plugin"] for s in snaps}
check("the cluster, pod and node are Instana snapshots",
      {"kubernetesCluster", "kubernetesPod", "kubernetesNode", "host"} <= plugins, str(plugins))
check("a Secret and an EndpointSlice are the cluster's alone",
      not any(s["kind"] in ("Secret", "EndpointSlice") for s in snaps))
host = next(s for s in snaps if s["plugin"] == "host")
check("the host carries the instance id from the provider id", host["data"]["instanceId"] == "i-node1")
knode = next(s for s in snaps if s["plugin"] == "kubernetesNode")
check("the node snapshot carries the provider id it shares with the host and the API",
      knode["data"].get("providerID") == "aws:///us-west-1a/i-node1", str(knode["data"]))
eps = {(e["serviceLabel"], e["label"]) for e in rows("instana_endpoints")}
check("one endpoint per operation", eps == {("frontend", "GET /cart"), ("cart", "oteldemo.CartService/GetCart"),
                                             ("cart", "HGET")}, str(eps))
traces = rows("instana_traces")
check("one trace per request, oldest first", [t["id"] for t in traces] == ["t1", "t2"],
      json.dumps([t["id"] for t in traces]))
check("a trace is rooted at the span with no parent", traces[0]["label"] == "GET /cart",
      json.dumps([t["label"] for t in traces]))
spans = {sp["endpoint"]["label"]: sp for sp in traces[0]["spans"]}
pairs = {(next(p["endpoint"]["label"] for p in traces[0]["spans"] if p["id"] == sp["parentId"]),
          sp["endpoint"]["label"]) for sp in traces[0]["spans"] if sp["parentId"]}
check("spans keep their parents, including within one service, so calls can be derived",
      pairs == {("GET /cart", "oteldemo.CartService/GetCart"), ("oteldemo.CartService/GetCart", "HGET")},
      str(pairs))
check("an erroneous span marks the trace", spans["HGET"]["erroneous"] and traces[0]["erroneous"])
check("no call is pre-aggregated: the trace is the record", not (out / "instana_calls.jsonl").exists())
cart = next(s for s in rows("instana_services") if s["label"] == "cart")
check("a service knows the pods that served it", cart["pod_uids"] == ["u-pod"])

print("\nevents and tickets")
events = {e["problem"]: e for e in rows("instana_events")}
pod_sid = next(s["snapshot_id"] for s in snaps if s["kind"] == "Pod" and s["uid"] == "u-pod")
check("an alert naming a pod is an issue on that pod", events["PodCrash"]["snapshotId"] == pod_sid)
check("an alert gone by the last snapshot is closed", events["Brief"]["state"] == "closed"
      and events["PodCrash"]["state"] == "open")
check("annotations are rewritten too", ACCOUNT not in events["PodCrash"]["detail"])
ticket = rows("servicenow_incidents")[0]
check("one ticket, opened at handover, naming what was firing in the application",
      ticket["opened_at"] == "2025-12-15 18:00:00" and "HighLatency" in ticket["short_description"]
      and "PodCrash" not in ticket["short_description"], json.dumps(ticket))
check("the ticket's correlation id is the Instana event it was raised for",
      ticket["correlation_id"] == events["HighLatency"]["eventId"], json.dumps(ticket))
check("nothing names the corpus or the case", "itbench" not in json.dumps(rows("k8s_clusters")).lower()
      and "case" not in ticket["short_description"].lower())

shutil.rmtree(work, ignore_errors=True)
print()
if FAILURES:
    print(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
    sys.exit(1)
print("all checks passed")

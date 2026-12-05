# Copyright IBM Corp. 2025, 2026
"""A made-up ITBench case, small enough to read, in the corpus's own layout.

    from fixture_case import ACCOUNT, write_case
    write_case(Path("/tmp/corpus"))      # writes <root>/7/1/...

The decomposer's test pins its rules on it, and the estate API's tests serve
what the decomposer makes of it.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import decompose  # noqa: E402

ACCOUNT = "someacct"          # stands in for the account a kops cluster is named after
KOPS = f"awx-exp-runner-{ACCOUNT}-runner-7-aws"


def write_case(root: Path) -> Path:
    case = root / "7" / "1"
    obs = case / "observability_information_from_clickhouse"
    (case / "topology_information").mkdir(parents=True)
    (case / "alerts").mkdir()
    obs.mkdir(parents=True)
    (case / "kubeconfig").write_text(
        "clusters:\n- cluster:\n    server: https://api-awx-exp-runner-x--zz9yy8-0a1b2c3d.elb.us-west-1.amazonaws.com\n"
        f"  name: {KOPS}.k8s.local\n")
    (case / "handing_over_to_agent.txt").write_text("2025-12-15T18-00-00.000000")

    def obj(kind, name, uid, ns="shop", **extra):
        o = {"apiVersion": decompose.API_VERSIONS.get(kind, "v1"), "kind": kind,
             "metadata": {"name": name, "namespace": ns, "uid": uid, "labels": {"app": name}}}
        o.update(extra)
        return o

    pod_old = obj("Pod", "cart-1", "u-pod", spec={"nodeName": "i-old"})
    pod_new = obj("Pod", "cart-1", "u-pod", spec={"nodeName": "i-node1"})
    node = obj("Node", "i-node1", "u-node", ns="",
               spec={"providerID": "aws:///us-west-1a/i-node1"},
               metadata={"name": "i-node1", "uid": "u-node",
                         "labels": {"kops.k8s.io/cluster": f"{KOPS}.k8s.local"}},
               status={"addresses": [{"type": "Hostname", "address": "ip-10-0-0-1.internal"}]})
    rows = [("2025-12-15 17:30:00.000", pod_old), ("2025-12-15 17:40:00.000", pod_new),
            ("2025-12-15 17:30:00.000", node),
            ("2025-12-15 17:30:00.000", obj("Secret", "s3-creds", "u-secret-watch",
                                             data={"bucket": f"s3://{ACCOUNT}-lastname/backups"}))]
    # Written the way the ClickHouse export writes it: tab-separated, the JSON
    # body CSV-quoted.
    with (obs / "k8s_objects_raw.tsv").open("w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t")
        w.writerow(["Timestamp", "Body"])
        for t, o in rows:
            w.writerow([t, json.dumps(o)])
    # The stream misses this EndpointSlice; the topology tool read it.
    topo = [
        {"id": "h1", "attributes": {"kind": "EndpointSlice", "name": "cart-abc", "namespace": "shop",
                                    "uid": "u-slice", "labels": json.dumps({"kubernetes.io/service-name": "cart"}),
                                    "owner_refs": "[]", "spec": "{}", "status": "{}",
                                    "full_config": json.dumps({"metadata": {"name": "cart-abc"}})}},
        # Dumped with the Python client's to_dict(): snake_case, {} for unset.
        {"id": "h4", "attributes": {"kind": "Pod", "name": "metrics-1", "namespace": "kube-system",
                                    "uid": "u-dump", "full_config": json.dumps({
                                        "api_version": "v1", "kind": "Pod",
                                        "metadata": {"name": "metrics-1", "namespace": "kube-system",
                                                     "creation_timestamp": "2025-12-15T17:00:00Z",
                                                     "deletion_timestamp": {},
                                                     "labels": {"app_tier": "metrics"},
                                                     "owner_references": [{"api_version": "apps/v1",
                                                                           "kind": "ReplicaSet",
                                                                           "name": "metrics-rs"}]},
                                        "spec": {"node_name": "i-node1",
                                                 "volumes": [{"name": "certs", "config_map": {},
                                                              "secret": {"secret_name": "metrics",
                                                                         "default_mode": 420}}]}})}},
        {"id": "h2", "attributes": {"kind": "ServiceOperation", "name": "cart-GET", "uid": ""}},
        {"id": "h3", "attributes": {"kind": "DIFF_EVENT", "name": "d", "uid": "u-diff"}},
    ]
    (case / "topology_information" / "init__nodes__2025-12-15T17-35-00.000000.json").write_text(json.dumps(topo))
    spans = [
        ("2025-12-15 17:31:00.000", "t1", "s1", "", "GET /cart", "frontend", "{'k8s.namespace.name': 'shop'}", "Ok"),
        ("2025-12-15 17:31:00.001", "t1", "s2", "s1", "oteldemo.CartService/GetCart", "cart",
         "{'k8s.pod.uid': 'u-pod', 'k8s.namespace.name': 'shop'}", "Ok"),
        ("2025-12-15 17:31:00.002", "t1", "s3", "s2", "HGET", "cart", "{'k8s.pod.uid': 'u-pod'}", "Error"),
        # A second request, a minute later: two traces, so a trace list pages.
        ("2025-12-15 17:32:00.000", "t2", "s4", "", "GET /cart", "frontend", "{'k8s.namespace.name': 'shop'}", "Ok"),
        ("2025-12-15 17:32:00.001", "t2", "s5", "s4", "oteldemo.CartService/GetCart", "cart",
         "{'k8s.pod.uid': 'u-pod', 'k8s.namespace.name': 'shop'}", "Ok"),
    ]
    head = "Timestamp\tTraceId\tSpanId\tParentSpanId\tSpanName\tServiceName\tResourceAttributes\tDuration\tStatusCode\n"
    (obs / "otel_traces_raw.tsv").write_text(
        head + "".join(f"{t}\t{tr}\t{s}\t{p}\t{n}\t{sv}\t{r}\t1000000\t{st}\n"
                       for t, tr, s, p, n, sv, r, st in spans))
    a1 = {"labels": {"alertname": "PodCrash", "namespace": "shop", "pod": "cart-1", "severity": "critical"},
          "annotations": {"description": f"crash on {KOPS}"}, "activeAt": "2025-12-15T17:50:00Z"}
    a2 = {"labels": {"alertname": "Brief", "namespace": "shop", "severity": "warning"},
          "annotations": {}, "activeAt": "2025-12-15T17:51:00Z"}
    # Firing in the application's namespace at handover: what the ticket is raised for.
    a3 = {"labels": {"alertname": "HighLatency", "namespace": "otel-demo", "severity": "warning"},
          "annotations": {"summary": "p99 latency over budget"}, "activeAt": "2025-12-15T17:55:00Z"}
    (case / "alerts" / "alerts_at_2025-12-15T17-52-00.000000.json").write_text(json.dumps([a1, a2]))
    (case / "alerts" / "alerts_at_2025-12-15T18-01-00.000000.json").write_text(json.dumps([a1, a3]))
    return root

# Copyright IBM Corp. 2025, 2026
"""The ITOM world as each cluster's Kubernetes API holds it.

Records in the shape the ITBench decomposer writes (`k8s_clusters`,
`k8s_objects`: the object as the API serves it in `body`, beside its lookup
columns), so the estate API's Kubernetes routes serve them unchanged.
"""

from __future__ import annotations

from typing import Any, Iterator

from world import World, iso

API_VERSIONS = {"Namespace": "v1", "Node": "v1", "Pod": "v1", "Service": "v1",
                "PersistentVolumeClaim": "v1", "PersistentVolume": "v1",
                "Deployment": "apps/v1", "ReplicaSet": "apps/v1", "StatefulSet": "apps/v1",
                "DaemonSet": "apps/v1"}


class Versions:
    """resourceVersions, increasing in the order objects are written."""

    def __init__(self) -> None:
        self.n = 100_000

    def __call__(self) -> str:
        self.n += 7
        return str(self.n)


def _rec(cluster: str, body: dict[str, Any]) -> dict[str, Any]:
    md = body["metadata"]
    return {"cluster": cluster, "kind": body["kind"], "api_version": body["apiVersion"],
            "namespace": md.get("namespace") or "", "name": md["name"], "uid": md["uid"],
            "resource_version": md["resourceVersion"], "observed_at": md["creationTimestamp"],
            "observed_by": "list", "body": body}


def _meta(kind: str, name: str, uid: str, rv: str, created: str, namespace: str | None = None,
          labels: dict | None = None, owners: list | None = None, **extra: Any) -> dict[str, Any]:
    md: dict[str, Any] = {"name": name, "uid": uid, "resourceVersion": rv,
                          "creationTimestamp": created}
    if namespace is not None:
        md["namespace"] = namespace
    if labels:
        md["labels"] = labels
    if owners:
        md["ownerReferences"] = owners
    md.update(extra)
    return {"apiVersion": API_VERSIONS[kind], "kind": kind, "metadata": md}


def labels_for(w) -> dict[str, str]:
    out = {"app": w.service, "app.kubernetes.io/name": w.service}
    if w.app:
        out["app.kubernetes.io/part-of"] = w.app
    return out


def clusters(world: World) -> list[dict[str, Any]]:
    return [{"cluster": c.name, "domain": c.name, "nodes": [h.fqdn for h in c.nodes],
             "distribution": c.distro, "version": c.version, "uid": c.uid,
             "apiServer": c.api_server} for c in world.clusters]


def objects(world: World) -> Iterator[dict[str, Any]]:
    rv = Versions()
    for c in world.clusters:
        for (cluster, name), uid in sorted(world.namespaces.items()):
            if cluster != c.name:
                continue
            # kube-system's uid is the cluster's: what kubeturbo and Instana key it by.
            uid = c.uid if name == "kube-system" else uid
            body = _meta("Namespace", name, uid, rv(), iso(c.nodes[0].created),
                         labels={"kubernetes.io/metadata.name": name})
            body["spec"] = {"finalizers": ["kubernetes"]}
            body["status"] = {"phase": "Active"}
            yield _rec(c.name, body)
        for h in c.nodes:
            roles = {"node-role.kubernetes.io/control-plane": ""} if h.role == "control-plane" \
                else {"node-role.kubernetes.io/worker": ""}
            body = _meta("Node", h.fqdn, h.node_uid, rv(), iso(h.created),
                         labels={"kubernetes.io/hostname": h.fqdn, "kubernetes.io/os": "linux",
                                 "kubernetes.io/arch": "amd64",
                                 "topology.kubernetes.io/zone": c.datacenter, **roles})
            body["spec"] = {"providerID": f"vsphere://{h.vm_uuid}"}
            body["status"] = {
                "addresses": [{"type": "InternalIP", "address": h.ip},
                              {"type": "Hostname", "address": h.fqdn}],
                "capacity": {"cpu": str(h.cpus), "memory": f"{h.memory_gb * 1024 * 1024}Ki",
                             "pods": "250" if c.distro == "openshift" else "110"},
                "allocatable": {"cpu": f"{h.cpus * 1000 - 250}m",
                                "memory": f"{h.memory_gb * 1024 * 1024 - 524288}Ki",
                                "pods": "250" if c.distro == "openshift" else "110"},
                "conditions": [{"type": "Ready", "status": "True", "reason": "KubeletReady",
                                "lastTransitionTime": iso(h.created)}],
                "nodeInfo": {"machineID": h.machine_id, "systemUUID": h.vm_uuid.upper(),
                             "kubeletVersion": c.version, "osImage": f"{h.os_name} {h.os_version}",
                             "containerRuntimeVersion": "containerd://1.7.22-k3s1" if c.runtime == "containerd"
                             else "cri-o://1.29.8-5.rhaos4.16.git", "operatingSystem": "linux",
                             "architecture": "amd64"}}
            yield _rec(c.name, body)
        for w in world.workloads:
            if w.cluster != c.name:
                continue
            labels = labels_for(w)
            created = iso(w.created)
            template = {"metadata": {"labels": labels}, "spec": {"containers": [
                {"name": n, "image": f"{img}:{tag}",
                 **({"ports": [{"containerPort": w.port, "protocol": "TCP"}]} if w.port and i == 0 else {})}
                for i, (n, img, tag, _svc) in enumerate(w.containers)]}}
            body = _meta(w.kind, w.name, w.uid, rv(), created, w.namespace, labels,
                         generation=3 if w.kind == "Deployment" else 1)
            spec: dict[str, Any] = {"selector": {"matchLabels": {"app": w.service}}, "template": template}
            ready = len(w.pods)
            if w.kind != "DaemonSet":
                spec["replicas"] = w.replicas
            if w.kind == "StatefulSet":
                spec["serviceName"] = w.name
            body["spec"] = spec
            if w.kind == "DaemonSet":
                body["status"] = {"desiredNumberScheduled": ready, "currentNumberScheduled": ready,
                                  "numberReady": ready, "numberAvailable": ready, "observedGeneration": 1}
            else:
                body["status"] = {"replicas": ready, "readyReplicas": ready, "availableReplicas": ready,
                                  "updatedReplicas": ready, "observedGeneration": body["metadata"]["generation"]}
            yield _rec(c.name, body)
            if w.kind == "Deployment":
                owner = [{"apiVersion": "apps/v1", "kind": "Deployment", "name": w.name, "uid": w.uid,
                          "controller": True, "blockOwnerDeletion": True}]
                rs = _meta("ReplicaSet", w.rs_name, w.rs_uid, rv(), created, w.namespace,
                           {**labels, "pod-template-hash": w.rs_name.rsplit("-", 1)[-1]}, owner)
                rs["spec"] = {"replicas": w.replicas, "selector": {"matchLabels": {"app": w.service}},
                              "template": template}
                rs["status"] = {"replicas": ready, "readyReplicas": ready, "availableReplicas": ready}
                yield _rec(c.name, rs)
            if w.ksvc_uid:
                svc = _meta("Service", w.name, w.ksvc_uid, rv(), created, w.namespace, labels)
                svc["spec"] = {"selector": {"app": w.service}, "type": "ClusterIP",
                               "clusterIP": f"172.30.{len(w.name)}.{(w.port + len(w.namespace)) % 250 + 2}",
                               "ports": [{"name": "http" if w.port in (80, 8080, 8443) else "tcp",
                                          "port": w.port, "targetPort": w.port, "protocol": "TCP"}]}
                svc["status"] = {"loadBalancer": {}}
                yield _rec(c.name, svc)
            for claim, claim_uid, volume, pv_uid in w.pvc:
                pvc = _meta("PersistentVolumeClaim", claim, claim_uid, rv(), created, w.namespace,
                            {"app": w.service})
                pvc["spec"] = {"accessModes": ["ReadWriteOnce"], "volumeName": volume,
                               "storageClassName": "thin-csi",
                               "resources": {"requests": {"storage": "20Gi"}}}
                pvc["status"] = {"phase": "Bound", "capacity": {"storage": "20Gi"}}
                yield _rec(c.name, pvc)
            for p in w.pods:
                owners = [{"apiVersion": "apps/v1", "kind": p.owner_kind, "name": p.owner_name,
                           "uid": p.owner_uid, "controller": True, "blockOwnerDeletion": True}]
                plabels = dict(labels)
                if w.kind == "Deployment":
                    plabels["pod-template-hash"] = w.rs_name.rsplit("-", 1)[-1]
                pod = _meta("Pod", p.name, p.uid, rv(), iso(p.created), p.namespace, plabels, owners)
                node = world.host(p.node)
                pod["spec"] = {"nodeName": node.fqdn, "restartPolicy": "Always",
                               "containers": [{"name": k.name, "image": f"{k.image}:{k.tag}",
                                               "resources": {"requests": {"cpu": f"{k.cpu_request_m}m",
                                                                          "memory": f"{k.mem_request_mi}Mi"}}}
                                              for k in p.containers]}
                runtime = "containerd" if c.runtime == "containerd" else "cri-o"
                pod["status"] = {
                    "phase": p.phase, "hostIP": node.ip, "podIP": p.ip, "qosClass": p.qos,
                    "startTime": iso(p.created),
                    "conditions": [{"type": "Ready", "status": "True"},
                                   {"type": "ContainersReady", "status": "True"}],
                    "containerStatuses": [{
                        "name": k.name, "ready": True, "started": True, "restartCount": k.restarts,
                        "image": f"{k.image}:{k.tag}", "imageID": f"{k.image}@{k.digest}",
                        "containerID": f"{runtime}://{k.container_id}",
                        "state": {"running": {"startedAt": iso(k.started)}}} for k in p.containers]}
                yield _rec(c.name, pod)
        # The volumes behind the claims.
        for w in world.workloads:
            if w.cluster != c.name:
                continue
            for claim, claim_uid, volume, pv_uid in w.pvc:
                pv = _meta("PersistentVolume", volume, pv_uid, rv(), iso(w.created))
                pv["spec"] = {"capacity": {"storage": "20Gi"}, "accessModes": ["ReadWriteOnce"],
                              "storageClassName": "thin-csi", "persistentVolumeReclaimPolicy": "Delete",
                              "claimRef": {"kind": "PersistentVolumeClaim", "namespace": w.namespace,
                                           "name": claim, "uid": claim_uid},
                              "csi": {"driver": "csi.vsphere.vmware.com",
                                      "volumeHandle": volume.replace("pvc-", "")}}
                pv["status"] = {"phase": "Bound"}
                yield _rec(c.name, pv)

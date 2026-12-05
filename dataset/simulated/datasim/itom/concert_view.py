# Copyright IBM Corp. 2025, 2026
"""The ITOM world as Concert holds it.

Records (each the Concert API's own item; `_` is the estate's bookkeeping):

  concert_applications       ApplicationV2, with a business unit and revenue
  concert_versions           ApplicationV2Version: every version of each, the
                             latest flagged
  concert_environments       Environment: one per (cluster, namespace) an
                             application runs in, and the database VM estate
  concert_deployments        Deployment: a version deployed into an environment
  concert_components         ApplicationComponentV2 per version: one per
                             service, with its source repository and build
                             artifact. The artifact's image digest is the digest
                             the version's containers run, the join between
                             Concert and Instana and Turbonomic
  concert_cve_findings       VulnerabilityFinding per version, on packages in
                             those artifacts (scan_object_attr2 is the digest)
  concert_exposures          Exposures per version (DAST findings on the front end)
  concert_infra_components   Components: the clusters and hosts each deployment
                             runs on, named as Turbonomic and Instana name them
                             (a host by its FQDN)
  concert_certificates       CertificateSummary: the ingress certificates
  concert_actions            Action: the resilience actions on an application
  concert_postures           PostureResponse: a resilience posture per deployment

Every value obeys the spec's patterns (datasim/itom/contract/concert.json):
no dots in a name, no spaces in a business unit, epoch seconds for times.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from world import NOW, World

ENV_BY_PLACE = {("k3s-main", "robot-shop"): ("robot-shop-prod", "production", "dc-north"),
                ("ocp-east", "robot-shop"): ("robot-shop-staging", "staging", "dc-east"),
                ("ocp-east", "airline"): ("airline-prod", "production", "dc-east"),
                ("k3s-main", "green-airline"): ("green-airline-prod", "production", "dc-north")}
VM_ENV = ("datacenter-vms", "production", "dc-north")

# Packages in the images, and the CVEs found in them: (component, package,
# type, version, fixed, cve, cvss, priority).
FINDINGS = [
    ("web", "lodash", "npm", "4.17.20", "4.17.21", "CVE-2021-23337", 7.2, "Priority 2"),
    ("web", "express", "npm", "4.18.2", "4.19.2", "CVE-2024-29041", 6.1, "Priority 3"),
    ("cart", "redis", "npm", "3.1.1", "3.1.2", "CVE-2021-29469", 7.5, "Priority 2"),
    ("catalogue", "mongoose", "npm", "5.13.14", "5.13.20", "CVE-2023-3696", 9.8, "Priority 1"),
    ("user", "jsonwebtoken", "npm", "8.5.1", "9.0.0", "CVE-2022-23529", 7.6, "Priority 2"),
    ("payment", "requests", "pypi", "2.25.1", "2.31.0", "CVE-2023-32681", 6.1, "Priority 3"),
    ("payment", "urllib3", "pypi", "1.26.4", "1.26.18", "CVE-2023-45803", 4.2, "Priority 4"),
    ("shipping", "spring-web", "maven", "5.3.18", "5.3.32", "CVE-2024-22243", 8.1, "Priority 1"),
    ("ratings", "openssl", "deb", "3.0.2", "3.0.13", "CVE-2023-5678", 5.3, "Priority 3"),
    ("dispatch", "golang.org/x/net", "golang", "0.7.0", "0.17.0", "CVE-2023-44487", 7.5, "Priority 1"),
    ("airline-ui", "axios", "npm", "0.21.1", "0.21.2", "CVE-2021-3749", 7.5, "Priority 2"),
    ("booking", "log4j-core", "maven", "2.14.1", "2.17.1", "CVE-2021-44228", 10.0, "Priority 1"),
    ("pricing", "jackson-databind", "maven", "2.13.2", "2.13.4.2", "CVE-2022-42003", 7.5, "Priority 2"),
    ("payment-gateway", "netty-codec-http", "maven", "4.1.86", "4.1.108", "CVE-2024-29025", 5.3, "Priority 3"),
    ("notification", "openssl", "deb", "3.0.2", "3.0.13", "CVE-2023-5678", 5.3, "Priority 3"),
    ("green-api", "flask", "pypi", "2.2.2", "2.2.5", "CVE-2023-30861", 7.5, "Priority 2"),
    ("carbon-calc", "numpy", "pypi", "1.21.0", "1.22.0", "CVE-2021-41495", 5.3, "Priority 4"),
    ("green-web", "glibc", "rpm", "2.34", "2.34-100", "CVE-2023-4911", 7.8, "Priority 1"),
]
LANG = {"npm": "nodejs", "pypi": "python", "maven": "java", "golang": "go", "deb": "debian", "rpm": "rhel"}


def _epoch(dt) -> int:
    return int(dt.timestamp())


class ConcertView:
    def __init__(self, world: World, instana, ids_only: bool = False) -> None:
        self.w = world
        self.ids = world.ids
        self.instana = instana
        self.apps: list[dict[str, Any]] = []
        self.versions: list[dict[str, Any]] = []
        self.envs: dict[str, dict[str, Any]] = {}
        self.deployments: list[dict[str, Any]] = []
        self.components: list[dict[str, Any]] = []
        self.findings: list[dict[str, Any]] = []
        self.exposures: list[dict[str, Any]] = []
        self.infra: dict[str, dict[str, Any]] = {}
        self.certificates: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []
        self.postures: list[dict[str, Any]] = []
        self.app_ids: dict[str, str] = {}
        self._build()

    def _env(self, name: str, purpose: str, region: str, k8s: str, desc: str) -> dict[str, Any]:
        if name not in self.envs:
            created = _epoch(NOW - timedelta(days=300))
            self.envs[name] = {
                "id": self.ids.uuid(), "name": name, "type": "kubernetes" if k8s else "vm",
                "region": region, "purpose": purpose, "description": desc,
                "tags": [{"name": purpose, "color": "#0f62fe"}], "auth_user_role": "admin",
                "created_on": created, "created_by": "platform-team", "last_updated_on": created,
                "last_updated_by": "platform-team", "number_of_deployments": 0,
                "number_of_hosts": 0, **({"platform_k8": k8s} if k8s else {}), "sample": False}
        return self.envs[name]

    def _infra(self, key: str, doc: dict[str, Any], env: str, deployment: str) -> None:
        got = self.infra.setdefault(key, {**doc, "_": {"deployments": []}})
        if [env, deployment] not in got["_"]["deployments"]:
            got["_"]["deployments"].append([env, deployment])

    def _build(self) -> None:
        w, ids, rng = self.w, self.ids, self.ids.rng
        for app in w.applications:
            app_id = ids.uuid()
            self.app_ids[app.name] = app_id
            latest = app.versions[-1]
            created = _epoch(app.versions[0].created - timedelta(days=30))
            bu = {"id": ids.uuid(), "name": app.business_unit.replace(" ", "-"),
                  "email": f"{app.owner_team}@itom-lab.example.com", "phone": "555-0100",
                  "properties": [{"name": "owner", "value": app.owner_team}]}
            version_docs = []
            for v in app.versions:
                rid = ids.uuid()
                version_docs.append((v, rid))
            latest_rid = version_docs[-1][1]
            self.apps.append({
                "id": app_id, "name": app.name, "latest": True, "status": "active",
                "auth_user_role": "admin", "version": latest.version, "application_release_id": latest_rid,
                "total_versions": len(app.versions), "tags": [{"name": app.owner_team, "color": "#24a148"}],
                "description": f"{app.title} application", "created_on": created, "created_by": app.owner_team,
                "last_updated_on": _epoch(latest.created), "last_updated_by": app.owner_team,
                "criticality": app.criticality, "data_sensitivity": 2 if app.criticality == 1 else 1,
                "sample": False,
                "_": {"business_unit": bu, "revenue": app.revenue, "owner_team": app.owner_team}})
            for v, rid in version_docs:
                deployments = []
                places = list(v.deployed_to)
                if places and app.databases:
                    places.append(("", "vms"))
                for cluster, ns in places:
                    if cluster:
                        ename, purpose, region = ENV_BY_PLACE[(cluster, ns)]
                        env = self._env(ename, purpose, region, cluster, f"{cluster} namespace {ns}")
                    else:
                        ename, purpose, region = VM_ENV
                        env = self._env(ename, purpose, region, "", "Database VM estate")
                    dname = f"{app.name}-{v.version}-{ename}"
                    d = {"id": ids.uuid(), "name": dname, "environment_id": env["id"], "environment_name": ename,
                         "application_id": app_id, "application_release_id": rid, "application_name": app.name,
                         "application_version": v.version, "tags": [{"name": purpose, "color": "#0f62fe"}],
                         "deployment_number": str(len(self.deployments) + 1),
                         "created_on": _epoch(v.created + timedelta(hours=1)), "created_by": "deploy-pipeline",
                         "last_updated_on": _epoch(v.created + timedelta(hours=1)), "last_updated_by": "deploy-pipeline",
                         "_": {"application_id": app_id, "version_id": rid, "environment_id": env["id"],
                               "cluster": cluster, "namespace": ns}}
                    env["number_of_deployments"] += 1
                    self.deployments.append(d)
                    deployments.append(d)
                    self._deploy_infra(app, d, cluster, ns)
                self.versions.append({
                    "id": rid, "application_id": app_id, "name": app.name, "latest": v.latest,
                    "status": "active" if v.deployed_to else "inactive", "auth_user_role": "admin",
                    "version": v.version, "application_release_id": rid, "tags": [{"name": app.owner_team,
                                                                                   "color": "#24a148"}],
                    "description": f"{app.title} {v.version}", "created_on": _epoch(v.created),
                    "created_by": app.owner_team, "last_updated_on": _epoch(v.created),
                    "last_updated_by": app.owner_team, "criticality": app.criticality,
                    "data_sensitivity": 2 if app.criticality == 1 else 1,
                    "business_name": app.business_unit.replace(" ", "-"), "revenue": float(app.revenue),
                    "sample": False, "deployment_count": len(deployments),
                    "build_artifact_count": 0, "source_repo_count": 0, "component_count": 0,
                    "business_units": bu, "properties": json.dumps([{"name": "owner", "value": app.owner_team}]),
                    "_": {"application_id": app_id}})
                self._components(app, v, app_id, rid, deployments)
            self._actions_postures(app, app_id, version_docs)
        for env in self.envs.values():
            env["number_of_hosts"] = sum(1 for c in self.infra.values() if c["type"] == "host"
                                         and any(e == env["name"] for e, _d in c["_"]["deployments"]))
        self._certificates()

    def _deploy_infra(self, app, d: dict, cluster: str, ns: str) -> None:
        created = _epoch(NOW - timedelta(days=200))
        base = {"is_archived": False, "system_tags": [], "tags": [], "created_on": created,
                "created_by": "concert-discovery", "last_updated_on": created,
                "last_updated_by": "concert-discovery", "link2lz": "", "ipv6_address": ""}
        if cluster:
            c = self.w.cluster(cluster)
            self._infra(f"cluster:{cluster}", {
                **base, "id": f"infra-{c.uid}", "name": cluster, "type": "cluster", "sub_type": "k8s",
                "provider": "openshift" if c.distro == "openshift" else "k3s", "reference_id": c.uid,
                "namespace": ns, "api_server": c.api_server, "ipv4_address": "",
                "metadata": json.dumps({"distribution": c.distro, "version": c.version}),
                "additional_data": json.dumps({"namespaces": [ns]})}, d["environment_name"], d["name"])
            nodes = sorted({p.node for p in self.w.pods if p.cluster == cluster and p.namespace == ns})
        else:
            nodes = sorted({db.host for db in self.w.databases if db.app == app.name})
        for n in nodes:
            h = self.w.host(n)
            self._infra(f"host:{n}", {
                **base, "id": f"infra-{h.vm_uuid}", "name": h.fqdn, "type": "host", "sub_type": "vm",
                "provider": "vmware", "reference_id": h.vm_uuid, "namespace": "", "api_server": "",
                "ipv4_address": h.ip,
                "metadata": json.dumps({"hostname": h.name, "os": f"{h.os_name} {h.os_version}",
                                        "cpu": h.cpus, "memory_gb": h.memory_gb}),
                "additional_data": json.dumps({"cluster": h.cluster or ""})}, d["environment_name"], d["name"])

    def _components(self, app, v, app_id: str, rid: str, deployments: list[dict]) -> None:
        ids, rng = self.ids, self.ids.rng
        spec_services = list(app.services)
        n_artifacts = 0
        comp_by_name = {}
        for svc in spec_services:
            images = [(svc, f"itom-lab/{app.name}/{svc}")]
            if app.name == "robot-shop" and svc == "dispatch":
                images.append(("dispatch-worker", "itom-lab/robot-shop/dispatch-worker"))
            artifacts = []
            for art_name, _repo in images:
                image = f"registry.itom-lab.example.com/{app.name}/{art_name}"
                artifacts.append({
                    "build_artifact_id": ids.uuid(), "build_artifact_name": art_name,
                    "build_artifact_type": "image", "build_artifact_instance_id": ids.uuid(),
                    "build_artifact_instance_name": image,
                    "build_artifact_instance_image_tag": v.version,
                    "build_artifact_instance_image_digest": ids.digest(image, v.version)})
            n_artifacts += len(artifacts)
            repo = {"source_repo_id": ids.uuid(), "source_repo_name": f"{app.name}-{svc}",
                    "source_repo_instance_id": ids.uuid(), "source_repo_instance_name": f"{app.name}-{svc}",
                    "source_repo_instance_repo_url": f"https://git.itom-lab.example.com/{app.name}/{svc}",
                    "source_repo_instance_branch": f"release/{v.version}"}
            comp = {"id": ids.uuid(), "name": svc, "internal": True, "source_repos": [repo],
                    "build_artifacts": artifacts,
                    "_": {"application_id": app_id, "version_id": rid}}
            self.components.append(comp)
            comp_by_name[svc] = comp
        for db in app.databases:
            self.components.append({"id": ids.uuid(), "name": db, "internal": False, "source_repos": [],
                                    "build_artifacts": [], "_": {"application_id": app_id, "version_id": rid}})
        ver = next(x for x in self.versions if x["id"] == rid)
        ver["build_artifact_count"] = n_artifacts
        ver["source_repo_count"] = len(spec_services)
        ver["component_count"] = len(spec_services) + len(app.databases)
        env_id = next((d["environment_id"] for d in deployments if d["_"]["cluster"]), None)
        for comp_name, pkg, ptype, pver, fixed, cve, cvss, prio in FINDINGS:
            comp = comp_by_name.get(comp_name)
            if comp is None:
                continue
            # A finding is fixed in a later version of robot-shop: 2.2.0 no longer has it.
            if app.name == "robot-shop" and v.version == "2.2.0" and comp_name in ("web", "catalogue"):
                continue
            art = comp["build_artifacts"][0]
            scanned = NOW - timedelta(days=rng.randrange(1, 20))
            f = {"id": ids.uuid(), "cve": cve, "cvss_score": cvss, "priority": prio,
                 "risk_score": round(min(10.0, cvss * rng.uniform(0.6, 1.0)), 1),
                 "occurrence_count": 1, "package_type": ptype, "package_name": pkg,
                 "package_path": f"/app/{LANG[ptype]}/{pkg.replace('/', '-')}", "package_version": pver,
                 "scan_object_id": art["build_artifact_instance_name"],
                 "scan_object_attr1": art["build_artifact_instance_image_tag"],
                 "scan_object_attr2": art["build_artifact_instance_image_digest"],
                 "scan_type": "image", "scan_systems": ["Trivy"], "application_id": app_id,
                 "application_release_id": rid, "application_name": app.name, "version": v.version,
                 "assessment_id": ids.uuid(), "assessment_state": "Open", "auth_user_role": "admin",
                 "has_fix": True, "issues": [], "fixed_version": fixed, "scan_date": _epoch(scanned),
                 "created_date": _epoch(scanned), "updated_date": _epoch(scanned),
                 "created_by": "concert-scanner", "last_updated_by": "concert-scanner",
                 "age": (NOW - scanned).days, "is_archived": False, "history": [],
                 "_": {"application_id": app_id, "version_id": rid,
                       "build_artifact_id": art["build_artifact_id"], "component": comp_name}}
            if env_id:
                f["environment_id"] = env_id
            self.findings.append(f)
        root = {"robot-shop": "web", "airline": "airline-ui", "green-airline": "green-web"}[app.name]
        for rule, sev, prio, count in (("missing-csp-header", "MEDIUM", "Priority 3", 4),
                                       ("cookie-without-secure-flag", "HIGH", "Priority 2", 2)):
            seen = NOW - timedelta(days=rng.randrange(1, 30))
            self.exposures.append({
                "id": ids.uuid(), "tool_names": ["ZAP"], "tool_version": "2.15.0", "rule_id": ids.hex(8),
                "rule_name": rule, "severity": sev, "priority": prio, "exposure_object_id": root,
                "exposure_path": f"/{app.name}/{root}", "description": rule.replace("-", " "),
                "count": count, "status": "open", "scan_type": "DAST", "exposure_type": "web",
                "last_updated_by": "concert-scanner", "created_on": _epoch(seen),
                "last_updated_on": _epoch(seen), "is_archived": False, "issues": [],
                "total_findings": count, "highest_finding_priority": prio,
                "_": {"application_id": app_id, "version_id": rid}})

    def _actions_postures(self, app, app_id: str, version_docs) -> None:
        ids, rng = self.ids, self.ids.rng
        latest_v, latest_rid = version_docs[-1]
        arts = [c for c in self.components if c["_"]["version_id"] == latest_rid and c["build_artifacts"]]
        statuses = ["created", "approval_awaiting", "scheduled", "success"]
        for i, comp in enumerate(arts[:4]):
            art = comp["build_artifacts"][0]
            when = NOW - timedelta(days=rng.randrange(1, 10))
            self.actions.append({
                "id": f"action-{1000 + len(self.actions)}",
                "actions_identifier": 1000 + len(self.actions), "target_component_type": "build_artifact",
                "target_component_identifier": art["build_artifact_id"],
                "target_component_metadata": {"image": art["build_artifact_instance_name"],
                                              "image_name": art["build_artifact_instance_name"],
                                              "image_tag": art["build_artifact_instance_image_tag"],
                                              "image_digest": art["build_artifact_instance_image_digest"],
                                              "type": "image"},
                "action_category": "recommendation", "action_type": "patch", "action_subtype": "image_rebuild",
                "action_details": json.dumps({"description": f"Rebuild {comp['name']} on a patched base image",
                                              "scheduled_date": _epoch(when + timedelta(days=3))}),
                "status": statuses[i % len(statuses)], "comments": "",
                "action_expected_outcome": json.dumps({"risk_reduction_percentage": 60 + 10 * (i % 3),
                                                       "num_cves_fixed": 1 + i}),
                "risk_type": "vulnerability", "risk_details": json.dumps({"cves": 1 + i}),
                "create_date": _epoch(when), "last_update_date": _epoch(when), "is_archived": False,
                "history": "[]", "application_name": app.name, "application_version": latest_v.version,
                "app_release_id": latest_rid, "nfr_types": ["security"], "role": "admin",
                "_": {"application_id": app_id}})
        for v, rid in version_docs:
            for d in self.deployments:
                if d["_"]["version_id"] != rid:
                    continue
                score = round(rng.uniform(55, 92), 1)
                self.postures.append({
                    "id": ids.uuid(), "app_release_version": v.version, "app_name": app.name,
                    "auth_user_role": "admin", "env_name": d["environment_name"], "is_primary": True,
                    "name": f"{d['name']}-posture", "comments": "", "profile_name": "default-resilience",
                    "target_type": "application_deployment", "target_name": app.name,
                    "app_release_id": rid, "env_id": d["environment_id"], "app_deployment_id": d["id"],
                    "app_deployment_name": d["name"], "is_sample": False,
                    "creation_ts": (NOW - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "created_by": "resilience-team",
                    "last_assessed_on": (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "last_assessed_score": score, "score_delta": round(rng.uniform(-6, 6), 1),
                    "expected_score": 90.0, "best_score": 95.0, "worst_score": 40.0, "average_score": 72.5,
                    "last_assessed_recommendations": "Add a second replica to every stateful component",
                    "last_assessed_risk": "medium" if score > 70 else "high", "last_assessed_cost": 0.0,
                    "_": {"application_id": app_id}})

    def _certificates(self) -> None:
        ids = self.ids
        for (cluster, ns), (ename, _p, _r) in sorted(ENV_BY_PLACE.items()):
            env = self.envs[ename]
            expiring = ename == "green-airline-prod"
            start = NOW - timedelta(days=350 if expiring else 60)
            end = start + timedelta(days=365)
            host = f"{ns}.{cluster}.itom-lab.example.com"
            self.certificates.append({
                "id": ids.uuid(), "owner": "platform-team@itom-lab.example.com",
                "subject": f"CN={ns}-{cluster}", "issuer": "CN=itom-lab-issuing-ca",
                "serial_number": ids.hex(20), "certificate_type": "TLS/server",
                "validity_start_date": _epoch(start), "validity_end_date": _epoch(end),
                "auth_user_role": "admin", "dns_names": host, "namespaces": [ns],
                "last_updated_on": _epoch(start), "last_updated_by": "cert-manager", "is_archived": False,
                "status": "VALID", "environment": {"id": env["id"], "name": ename}, "issues": [],
                "access_points": [{"id": ids.uuid(), "host_name": f"{ns}-ingress", "is_public": True}],
                "with_open_tickets": False, "cluster_name": cluster, "secret_key": f"{ns}-tls",
                "table_data": []})

    def records(self) -> dict[str, list[dict[str, Any]]]:
        def by_id(rows):
            return sorted(rows, key=lambda r: str(r["id"]))
        return {
            "concert_applications": by_id(self.apps),
            "concert_versions": by_id(self.versions),
            "concert_environments": by_id(self.envs.values()),
            "concert_deployments": by_id(self.deployments),
            "concert_components": by_id(self.components),
            "concert_cve_findings": by_id(self.findings),
            "concert_exposures": by_id(self.exposures),
            "concert_infra_components": by_id(self.infra.values()),
            "concert_certificates": by_id(self.certificates),
            "concert_actions": by_id(self.actions),
            "concert_postures": by_id(self.postures),
        }

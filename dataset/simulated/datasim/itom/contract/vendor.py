#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""Vendor the response schemas the ITOM estate's routes are held to.

    python3 -I datasim/itom/contract/vendor.py <data-model-graphql checkout>

Reads the products' official API specs as ITOM's DAL carries them
(src/mesh/instana/openapi.json, src/mesh/turbonomic/swagger.json,
src/mesh/concert/openapi-v2.json) and writes, per product, only the response
schema of each operation the estate API serves, with every schema it refers
to, to <product>.json beside this file. Each file names the spec it came from
and, per operation, the method, path and status. The specs' `example` and
`examples` values are left out: nothing validates against them, and they
carry made-up names and addresses. The specs are data: this
parses them as JSON and runs nothing in that checkout.

The vendored files are committed, so the tests need no checkout; run this
again when the DAL's copy of a spec moves.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# product -> (spec file in the DAL, [(operationId, method, path, status)])
OPERATIONS = {
    "instana": ("src/mesh/instana/openapi.json", [
        ("getApplications", "get", "/api/application-monitoring/applications", "200"),
        ("getApplicationServices", "get", "/api/application-monitoring/applications;id=<appId>/services", "200"),
        ("getEntities", "post", "/api/infrastructure-monitoring/analyze/entities", "200"),
        ("getSnapshot", "get", "/api/infrastructure-monitoring/snapshots/{id}", "200"),
        ("getEvents", "get", "/api/events", "200"),
        ("getAllReleases", "get", "/api/releases", "200"),
        ("getAllSloConfigs", "get", "/api/settings/slo", "200"),
    ]),
    "turbonomic": ("src/mesh/turbonomic/swagger.json", [
        ("getSearchResults", "get", "/search", "200"),
        ("getMembersBasedOnCriteria", "post", "/search", "200"),
        ("getEntityByUuid", "get", "/entities/{entity_Uuid}", "200"),
        ("getSupplyChainByEntityUuid", "get", "/entities/{entity_Uuid}/supplychains", "200"),
        ("getCurrentActionsByEntityUuid", "get", "/entities/{entity_Uuid}/actions", "200"),
        ("getActionsByEntityUuid", "post", "/entities/{entity_Uuid}/actions", "200"),
        ("getAspectsByEntityUuid", "get", "/entities/{entity_Uuid}/aspects", "200"),
        ("getEntityStatsByUuid", "get", "/entities/{entity_Uuid}/stats", "200"),
        ("getCurrentActionsByMarketUuid", "get", "/markets/{market_Uuid}/actions", "200"),
        ("getSupplychainByMarketUuid", "get", "/markets/{market_Uuid}/supplychains", "200"),
        ("getActionsByMarketUuid", "post", "/markets/{market_Uuid}/actions", "200"),
        ("getTargets", "get", "/targets", "200"),
        ("createGroup", "post", "/groups", "200"),
        ("getMembersByGroupUuid", "get", "/groups/{group_Uuid}/members", "200"),
        ("getLoggedUser", "get", "/users/me", "200"),
    ]),
    "concert": ("src/mesh/concert/openapi-v2.json", [
        ("list_applications_v2", "get", "/core/api/v2/applications", "200"),
        ("get_application_v2", "get", "/core/api/v2/applications/{application_id}", "200"),
        ("list_application_versions", "get", "/core/api/v2/applications/{application_id}/versions", "200"),
        ("get_application_version", "get",
         "/core/api/v2/applications/{application_id}/versions/{application_release_id}", "200"),
        ("list_application_version_deployments", "get",
         "/core/api/v2/applications/{application_id}/versions/{application_release_id}/deployments", "200"),
        ("list_application_version_components", "get",
         "/core/api/v2/applications/{application_id}/versions/{application_release_id}/components", "200"),
        ("list_application_version_cve_findings", "get",
         "/core/api/v2/applications/{application_id}/versions/{application_release_id}/cve_findings", "200"),
        ("list_application_exposures_v2", "get",
         "/core/api/v2/applications/{application_id}/versions/{application_release_id}/exposures", "200"),
        ("list_all_applications", "get", "/core/api/v1/applications", "200"),
        ("list_application_environments", "get", "/core/api/v1/applications/{application_id}/environments", "200"),
        ("list_application_exposures", "get", "/core/api/v1/applications/{application_id}/exposures", "200"),
        ("list_environment_deployments", "get", "/core/api/v2/environments/{environment_id}/deployments", "200"),
        ("list_build_artifact_cves", "get", "/core/api/v1/build_artifacts/{build_artifact_id}/cves", "200"),
        ("list_certificates", "get", "/core/api/v1/certificates", "200"),
        ("get_cve_highlights", "get", "/core/api/v1/vulnerability/cve_highlights", "200"),
        ("search_infrastructure_components", "post", "/ingestion/api/v1/infrastructure/search", "201"),
        ("search_actions", "post", "/ingestion/api/v1/actions/search", "201"),
        ("get_scores", "get", "/ingestion/api/v1/scores", "200"),
        ("listPostures", "get", "/resilience/assessment/api/v1/posture", "200"),
    ]),
}


def _refs(node, out: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            out.add(ref)
        for v in node.values():
            _refs(v, out)
    elif isinstance(node, list):
        for v in node:
            _refs(v, out)


def _strip(node):
    """The schema without its examples."""
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in ("example", "examples")}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def _lookup(spec: dict, ref: str):
    node = spec
    for part in ref.lstrip("#/").split("/"):
        node = node[part]
    return node


def vendor(checkout: Path, product: str) -> dict:
    rel, ops = OPERATIONS[product]
    spec = json.loads((checkout / rel).read_text(encoding="utf-8"))
    out = {"source": f"ITOM data-model-graphql {rel}", "info": {k: spec.get("info", {}).get(k)
                                                                for k in ("title", "version")},
           "operations": {}, "schemas": {}}
    pending: set[str] = set()
    for op_id, method, path, status in ops:
        op = spec["paths"][path][method]
        if op.get("operationId") != op_id:
            raise SystemExit(f"{product}: {method.upper()} {path} is {op.get('operationId')}, not {op_id}")
        resp = op["responses"][status]
        schema = resp.get("schema")  # Swagger 2
        if schema is None:
            content = resp.get("content", {})
            media = content.get("application/json") or next(iter(content.values()), {})
            schema = media.get("schema", {})
        schema = _strip(schema)
        out["operations"][op_id] = {"method": method.upper(), "path": path, "status": int(status),
                                    "schema": schema}
        _refs(schema, pending)
    seen: set[str] = set()
    while pending:
        ref = pending.pop()
        if ref in seen:
            continue
        seen.add(ref)
        node = _strip(_lookup(spec, ref))
        out["schemas"][ref] = node
        _refs(node, pending)
    out["schemas"] = dict(sorted(out["schemas"].items()))
    return out


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    checkout = Path(sys.argv[1])
    for product in OPERATIONS:
        doc = vendor(checkout, product)
        (HERE / f"{product}.json").write_text(json.dumps(doc, indent=1, sort_keys=False) + "\n",
                                              encoding="utf-8")
        print(f"{product}: {len(doc['operations'])} operations, {len(doc['schemas'])} schemas")
    return 0


if __name__ == "__main__":
    sys.exit(main())

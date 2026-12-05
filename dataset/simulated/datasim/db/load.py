#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""Load the simulated estate into datasim's schema.

    python3 load.py --itbench /corpus --cases 9,16,21,25,33,81,91
    python3 load.py --records /path/to/decomposed     # already taken apart
    python3 load.py --itom                            # the generated ITOM estate

Connects with the usual PG* variables, as the superuser. Takes the corpus apart
with itbench/decompose.py (or, with --itom, generates the ITOM estate with
itom/estate.py), then replaces every table in the `datasim` schema in one
transaction, so the estate API sees the old estate or the new one and never half
of each. Which estate a release loads is its configuration (the chart's
`estate.source`); the tables are the same, and an estate leaves the tables it
does not write empty.

The schema is applied first, in the same transaction. Every statement in it is
IF NOT EXISTS, so a database created before a table was added (the ITBench
release's, before the ITOM tables) gains it, and one that has it is unchanged.

The records travel as JSON lines through psql's \\copy into a jsonb column, then
into the tables with their lookup columns read out of the JSON. Quote and
delimiter are two control characters JSON never leaves unescaped, so a line
arrives as exactly one value whatever it holds. psql is the only client: the
image this runs in is a Postgres image, and a Python driver would be a
dependency for one bulk load.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

# decomposer table file -> (schema table, lookup columns as SQL over `doc`)
TABLES = {
    "k8s_clusters": ("k8s_cluster", "doc->>'cluster', doc->>'domain'"),
    "k8s_objects": ("k8s_object", "doc->>'uid', doc->>'cluster', doc->>'kind', doc->>'api_version', "
                                  "coalesce(doc->>'namespace', ''), doc->>'name', "
                                  "nullif(doc->>'observed_at', '')::timestamptz"),
    "instana_snapshots": ("instana_snapshot", "doc->>'snapshot_id', doc->>'cluster', doc->>'plugin', "
                                              "doc->>'kind', coalesce(doc->>'uid', ''), doc->>'label'"),
    "instana_services": ("instana_service", "doc->>'id', doc->>'cluster', doc->>'label'"),
    "instana_endpoints": ("instana_endpoint", "doc->>'id', doc->>'cluster', doc->>'serviceId', doc->>'label'"),
    "instana_traces": ("instana_trace", "doc->>'id', doc->>'cluster', (doc->>'startTime')::bigint"),
    "instana_events": ("instana_event", "doc->>'eventId', doc->>'cluster', (doc->>'start')::bigint, "
                                        "(doc->>'end')::bigint, doc->>'snapshotId'"),
    "servicenow_incidents": ("servicenow_incident", "doc->>'sys_id', doc->>'number'"),
    # The ITOM estate's own tables. `_` is the estate's bookkeeping in a record.
    "instana_applications": ("instana_application", "doc->>'id', doc->>'label'"),
    "instana_releases": ("instana_release", "doc->>'id'"),
    "instana_slos": ("instana_slo", "doc->>'id'"),
    "turbo_targets": ("turbo_target", "doc->>'uuid'"),
    "turbo_entities": ("turbo_entity", "doc->>'uuid', doc->>'className', doc->>'displayName'"),
    "turbo_supply_edges": ("turbo_supply_edge", "doc->>'id', doc->>'consumer', doc->>'provider'"),
    "turbo_actions": ("turbo_action", "doc->>'uuid', doc->'target'->>'uuid', doc->>'actionType'"),
    "concert_applications": ("concert_application", "doc->>'id', doc->>'name'"),
    "concert_versions": ("concert_version", "doc->>'id', doc->'_'->>'application_id'"),
    "concert_environments": ("concert_environment", "doc->>'id', doc->>'name'"),
    "concert_deployments": ("concert_deployment", "doc->>'id', doc->'_'->>'application_id', "
                                                  "doc->'_'->>'version_id', doc->'_'->>'environment_id'"),
    "concert_components": ("concert_component", "doc->>'id', doc->'_'->>'application_id', "
                                                "doc->'_'->>'version_id', doc->>'name'"),
    "concert_cve_findings": ("concert_cve_finding", "doc->>'id', doc->'_'->>'application_id', "
                                                    "doc->'_'->>'version_id', doc->>'cve'"),
    "concert_exposures": ("concert_exposure", "doc->>'id', doc->'_'->>'version_id'"),
    "concert_actions": ("concert_action", "doc->>'id', doc->>'application_name'"),
    "concert_postures": ("concert_posture", "doc->>'id', doc->>'app_name'"),
    "concert_infra_components": ("concert_infra_component", "doc->>'id', doc->>'type', doc->>'name'"),
    "concert_certificates": ("concert_certificate", "doc->>'id'"),
}


def script(records: Path) -> tuple[str, dict[str, int]]:
    """The psql script that replaces the estate, and the row count per table."""
    lines = ["\\set ON_ERROR_STOP on", "BEGIN;", "SET client_min_messages = warning;",
             (HERE / "schema.sql").read_text(encoding="utf-8"),
             "CREATE TEMP TABLE incoming (doc jsonb) ON COMMIT DROP;",
             "TRUNCATE " + ", ".join(f"datasim.{t}" for t, _ in TABLES.values()) + ";"]
    counts: dict[str, int] = {}
    for name, (table, cols) in TABLES.items():
        path = records / f"{name}.jsonl"
        counts[table] = sum(1 for _ in path.open(encoding="utf-8")) if path.exists() else 0
        if not counts[table]:
            continue
        lines += ["TRUNCATE incoming;",
                  f"\\copy incoming (doc) FROM '{path}' WITH (FORMAT csv, QUOTE E'\\x01', DELIMITER E'\\x02')",
                  f"INSERT INTO datasim.{table} SELECT {cols}, doc FROM incoming;"]
    lines += [f"INSERT INTO datasim.load (counts) VALUES ('{json.dumps(counts)}'::jsonb);", "COMMIT;"]
    return "\n".join(lines) + "\n", counts


def load(records: Path, psql: str = "psql") -> dict[str, int]:
    text, counts = script(records)
    with tempfile.NamedTemporaryFile("w", suffix=".sql", delete=False) as fh:
        fh.write(text)
        path = fh.name
    try:
        subprocess.run([psql, "-X", "-q", "-f", path], check=True)
    finally:
        os.unlink(path)
    return counts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--itbench", help="the corpus to take apart")
    src.add_argument("--records", help="records already taken apart")
    src.add_argument("--itom", action="store_true", help="generate and load the ITOM estate")
    ap.add_argument("--cases", default="9,16,21,25,33,81,91")
    args = ap.parse_args()

    if args.records:
        counts = load(Path(args.records))
    elif args.itom:
        for d in (HERE / "itom", HERE.parent / "itom"):
            sys.path.insert(0, str(d))
        import estate  # noqa: E402
        with tempfile.TemporaryDirectory(prefix="itom-records-") as tmp:
            estate.write(Path(tmp))
            counts = load(Path(tmp))
    else:
        sys.path.insert(0, str(HERE / "itbench"))
        sys.path.insert(0, str(HERE.parent / "itbench"))
        import decompose  # noqa: E402
        with tempfile.TemporaryDirectory(prefix="source-records-") as tmp:
            decompose.decompose(Path(args.itbench), [int(c) for c in args.cases.split(",")], Path(tmp))
            counts = load(Path(tmp))
    print(json.dumps(counts, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

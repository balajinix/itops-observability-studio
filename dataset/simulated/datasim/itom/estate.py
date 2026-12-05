#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""Generate the ITOM estate: one seeded world, as Kubernetes, Instana,
Turbonomic and Concert hold it.

    python3 estate.py OUT_DIR        # write the records as JSON lines
    python3 ../db/load.py --itom     # generate and load into datasim-db

The records are JSON lines, one file per table, in the layout the ITBench
decomposer writes (`<table>.jsonl`), so the same loader (../db/load.py), the
same store (../itbench/api/estate_store.py: FileEstate over this directory,
PgEstate over the database) and the same estate API serve either estate.
world.py holds the facts, and *_view.py each product's view of them. The seed
is fixed: two runs write the same bytes.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import k8s_view  # noqa: E402
from concert_view import ConcertView  # noqa: E402
from instana_view import InstanaView  # noqa: E402
from turbo_view import TurboView  # noqa: E402
from world import SEED, build  # noqa: E402


def records(seed: int = SEED) -> dict[str, list[dict[str, Any]]]:
    """Every table of the estate, each a list of records in key order."""
    world = build(seed)
    out: dict[str, list[dict[str, Any]]] = {
        "k8s_clusters": k8s_view.clusters(world),
        "k8s_objects": list(k8s_view.objects(world)),
    }
    instana = InstanaView(world)
    concert = ConcertView(world, instana)
    turbo = TurboView(world, instana, concert.app_ids, concert.components, concert.versions)
    out.update(instana.records())
    out.update(concert.records())
    out.update(turbo.records())
    return out


def write(out_dir: Path, seed: int = SEED) -> dict[str, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for table, rows in records(seed).items():
        with (out_dir / f"{table}.jsonl").open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, sort_keys=True) + "\n")
        counts[table] = len(rows)
    return counts


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    print(json.dumps(write(Path(sys.argv[1])), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

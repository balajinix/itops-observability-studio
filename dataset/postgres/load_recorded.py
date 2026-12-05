#!/usr/bin/env python3
# Copyright IBM Corp. 2025, 2026
"""Print the recorded responses as rows for psql's \\copy into recorded.response.

    python3 load_recorded.py ../recorded | psql -c "\\copy recorded.response ..."

Quote and delimiter are the control characters 0x01 and 0x02, which JSON never leaves
unescaped, so each JSON document arrives as one value (as datasim's loader does).
"""
import json
import sys
from pathlib import Path

d = Path(sys.argv[1])
counts = json.loads((d / "_manifest.json").read_text())["recordings"]
for f in sorted(d.glob("*.json")):
    if f.name.startswith("_"):
        continue
    doc = json.dumps(json.loads(f.read_text()), separators=(",", ":"))
    sys.stdout.write(f"{f.stem}\x02{counts.get(f.stem, 0)}\x02{doc}\n")

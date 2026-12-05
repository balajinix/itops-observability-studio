# Copyright IBM Corp. 2025, 2026
"""Check a response against a vendored schema (vendor.py's files). Stdlib.

    from schema_check import Contract
    c = Contract("concert")                         # concert.json beside this file
    problems = c.check("list_applications_v2", body)   # [] when it conforms

The subset of JSON Schema (OpenAPI 3 and Swagger 2) the products' specs use:
$ref, type (with OpenAPI's `nullable`), required, properties,
additionalProperties, items, enum, pattern, minimum and maximum, minLength and
maxLength, allOf, oneOf and anyOf. A field the schema does not name is allowed,
as the specs allow it. A null is a problem unless the schema says nullable: a
product that leaves a field out does not send it as null.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TYPES = {"string": str, "boolean": bool, "object": dict, "array": list}


class Contract:
    def __init__(self, product: str) -> None:
        doc = json.loads((HERE / f"{product}.json").read_text(encoding="utf-8"))
        self.source = doc["source"]
        self.operations = doc["operations"]
        self.schemas = doc["schemas"]

    def check(self, operation: str, value: Any) -> list[str]:
        problems: list[str] = []
        self._check(self.operations[operation]["schema"], value, "$", problems, 0)
        return problems[:20]

    def _check(self, schema: dict, value: Any, at: str, out: list[str], depth: int) -> None:
        if depth > 60 or not isinstance(schema, dict):
            return
        if "$ref" in schema:
            self._check(self.schemas[schema["$ref"]], value, at, out, depth + 1)
            return
        for part in schema.get("allOf", []):
            self._check(part, value, at, out, depth + 1)
        for key in ("oneOf", "anyOf"):
            if key in schema:
                tries = []
                for part in schema[key]:
                    got: list[str] = []
                    self._check(part, value, at, got, depth + 1)
                    tries.append(got)
                if not any(not t for t in tries):
                    out.append(f"{at}: matches none of {key}: {tries[0][:2]}")
        if value is None:
            if not schema.get("nullable") and schema.get("type"):
                out.append(f"{at}: null, and the schema is not nullable")
            return
        kind = schema.get("type")
        if kind == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                out.append(f"{at}: {value!r} is not an integer")
                return
        elif kind == "number":
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                out.append(f"{at}: {value!r} is not a number")
                return
        elif kind in TYPES and not isinstance(value, TYPES[kind]):
            out.append(f"{at}: {type(value).__name__} where the schema has {kind}")
            return
        if "enum" in schema and value not in schema["enum"]:
            out.append(f"{at}: {value!r} is not one of {schema['enum'][:8]}")
        if isinstance(value, str):
            if "pattern" in schema and not re.search(schema["pattern"], value):
                out.append(f"{at}: {value!r} does not match {schema['pattern']}")
            if len(value) < schema.get("minLength", 0):
                out.append(f"{at}: {value!r} is shorter than {schema['minLength']}")
            if "maxLength" in schema and len(value) > schema["maxLength"]:
                out.append(f"{at}: {value!r} is longer than {schema['maxLength']}")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in schema and value < schema["minimum"]:
                out.append(f"{at}: {value} is below {schema['minimum']}")
            if "maximum" in schema and value > schema["maximum"]:
                out.append(f"{at}: {value} is above {schema['maximum']}")
        if isinstance(value, dict):
            for req in schema.get("required", []):
                if req not in value:
                    out.append(f"{at}: lacks required {req}")
            props = schema.get("properties", {})
            for k, v in value.items():
                if k in props:
                    self._check(props[k], v, f"{at}.{k}", out, depth + 1)
                elif isinstance(schema.get("additionalProperties"), dict):
                    self._check(schema["additionalProperties"], v, f"{at}.{k}", out, depth + 1)
        if isinstance(value, list) and "items" in schema:
            for i, v in enumerate(value):
                self._check(schema["items"], v, f"{at}[{i}]", out, depth + 1)

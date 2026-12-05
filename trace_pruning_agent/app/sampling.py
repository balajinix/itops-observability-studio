"""Trace sampling: fetch traces from the demo's GraphQL API, compare sampling methods on them,
and apply one.

Everything here is plain, seeded Python, so the same request always gives the same numbers.
The agent (agent.py) only decides what to run; it never computes or rewrites a number.

A method keeps a fixed budget of traces (the sampling rate times the number of traces), so the
methods are compared on equal storage. Each is scored on what the kept sample still shows:
  errors kept     share of the traces with an error that are kept
  slow kept       share of the slowest tenth of traces that are kept
  services kept   share of the services that still have at least one trace
  endpoints kept  share of the endpoints that still have at least one trace
The score is the mean of the four. Data saved is the share of calls (spans) dropped.
"""
from __future__ import annotations

import json
import math
import os
import random
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import httpx

GRAPHQL_ENDPOINT = os.getenv("GRAPHQL_ENDPOINT", "http://127.0.0.1:4000/")
TRACE_LIMIT = int(os.getenv("TRACE_LIMIT", "2000"))
SEED = int(os.getenv("SAMPLING_SEED", "7"))
DEFAULT_RATE = 0.3
SLOW_SHARE = 0.10  # the slowest tenth of traces counts as "slow"


def traces_query(limit: int = TRACE_LIMIT, service: Optional[str] = None) -> str:
    """The GraphQL query the agent runs. Shown to the user as it is."""
    args = [f"first: {int(limit)}"]
    if service:
        args.insert(0, f"serviceLabel: {json.dumps(service)}")
    return (
        "query {\n"
        f"  itbench_traces({', '.join(args)}) {{\n"
        "    id label startTime durationMs erroneous\n"
        "    service { label }\n"
        "    endpoint { label }\n"
        "    calls { id }\n"
        "  }\n"
        "}"
    )


class GraphQLError(RuntimeError):
    pass


def fetch_traces(query: str, endpoint: str = GRAPHQL_ENDPOINT, timeout: float = 60.0) -> List[dict]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    token = os.getenv("GRAPHQL_AUTH_TOKEN")
    if token:
        headers["Authorization"] = f"apikey {token}"
    try:
        r = httpx.post(endpoint, json={"query": query}, headers=headers, timeout=timeout)
    except httpx.HTTPError as e:
        raise GraphQLError(f"could not reach the GraphQL API at {endpoint}: {e}") from e
    try:
        body = r.json()
    except ValueError as e:
        raise GraphQLError(f"the GraphQL API answered HTTP {r.status_code} without JSON") from e
    if body.get("errors"):
        raise GraphQLError("the GraphQL API returned an error: " + str(body["errors"][0].get("message")))
    return (body.get("data") or {}).get("itbench_traces") or []


# ---- facts about one trace -----------------------------------------------------------------

def _service(t: dict) -> str:
    return ((t.get("service") or {}).get("label")) or "unknown"


def _endpoint(t: dict) -> str:
    return ((t.get("endpoint") or {}).get("label")) or t.get("label") or "unknown"


def _calls(t: dict) -> int:
    return max(1, len(t.get("calls") or []))


def _start(t: dict) -> Optional[float]:
    s = t.get("startTime")
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def within_window(traces: List[dict], window_s: Optional[int]) -> List[dict]:
    """The traces that started in the last window_s seconds before the latest trace."""
    if not window_s:
        return traces
    starts = [s for s in (_start(t) for t in traces) if s is not None]
    if not starts:
        return traces
    latest = max(starts)
    return [t for t in traces if (_start(t) or latest) >= latest - window_s]


# ---- sampling methods ----------------------------------------------------------------------
# Each takes (traces, budget, rng) and returns the indices of the traces it keeps.

def _fill(chosen: List[int], pool: List[int], budget: int, rng: random.Random) -> List[int]:
    """Top chosen up to budget with a random pick from pool."""
    have = set(chosen)
    rest = [i for i in pool if i not in have]
    rng.shuffle(rest)
    return chosen + rest[: max(0, budget - len(chosen))]


def random_sampling(traces, budget, rng):
    idx = list(range(len(traces)))
    rng.shuffle(idx)
    return idx[:budget]


def error_first(traces, budget, rng):
    errors = [i for i, t in enumerate(traces) if t.get("erroneous")]
    rng.shuffle(errors)
    return _fill(errors[:budget], list(range(len(traces))), budget, rng)


def errors_and_slow_first(traces, budget, rng):
    errors = [i for i, t in enumerate(traces) if t.get("erroneous")]
    slow = slow_set(traces)
    keep = errors + [i for i in sorted(slow, key=lambda i: -(traces[i].get("durationMs") or 0)) if i not in set(errors)]
    return _fill(keep[:budget], list(range(len(traces))), budget, rng)


def every_endpoint(traces, budget, rng):
    """At least one trace for each endpoint (preferring one with an error), then a random fill."""
    by_ep: Dict[str, List[int]] = {}
    for i, t in enumerate(traces):
        by_ep.setdefault(_endpoint(t), []).append(i)
    keep = []
    for ep in sorted(by_ep):
        members = by_ep[ep]
        errs = [i for i in members if traces[i].get("erroneous")]
        keep.append(rng.choice(errs or members))
    rng.shuffle(keep)
    return _fill(keep[:budget], list(range(len(traces))), budget, rng)


METHODS: Dict[str, tuple[str, Callable]] = {
    "random": ("Random: keep a random share of traces", random_sampling),
    "error_first": ("Errors first: keep every trace with an error, then a random share", error_first),
    "errors_and_slow": ("Errors and slow first: keep traces with an error and the slowest traces, then a random share",
                        errors_and_slow_first),
    "every_endpoint": ("Every endpoint: keep at least one trace per endpoint, then a random share", every_endpoint),
}


def slow_set(traces: List[dict]) -> set:
    n = max(1, math.ceil(len(traces) * SLOW_SHARE))
    order = sorted(range(len(traces)), key=lambda i: -(traces[i].get("durationMs") or 0))
    return set(order[:n])


def budget_for(n: int, rate: float) -> int:
    return max(1, min(n, round(n * rate)))


def apply(traces: List[dict], method: str, rate: float, seed: int = SEED) -> List[int]:
    if method not in METHODS:
        raise ValueError(f"unknown sampling method {method!r}; known: {', '.join(METHODS)}")
    rng = random.Random(f"{seed}:{method}:{rate}:{len(traces)}")
    return sorted(set(METHODS[method][1](traces, budget_for(len(traces), rate), rng)))


def score(traces: List[dict], kept: List[int]) -> Dict[str, Any]:
    keep = set(kept)
    errors = [i for i, t in enumerate(traces) if t.get("erroneous")]
    slow = slow_set(traces)
    services = {_service(t) for t in traces}
    endpoints = {_endpoint(t) for t in traces}
    share = lambda part, whole: 1.0 if not whole else part / whole  # noqa: E731
    total_calls = sum(_calls(t) for t in traces)
    kept_calls = sum(_calls(traces[i]) for i in keep)
    m = {
        "traces_kept": len(keep),
        "errors_kept": share(sum(i in keep for i in errors), len(errors)),
        "errors_kept_n": sum(i in keep for i in errors),
        "errors_total": len(errors),
        "slow_kept": share(len(slow & keep), len(slow)),
        "services_kept": share(len({_service(traces[i]) for i in keep}), len(services)),
        "endpoints_kept": share(len({_endpoint(traces[i]) for i in keep}), len(endpoints)),
        "data_saved": 1 - share(kept_calls, total_calls),
    }
    m["score"] = (m["errors_kept"] + m["slow_kept"] + m["services_kept"] + m["endpoints_kept"]) / 4
    m["lost_services"] = sorted(services - {_service(traces[i]) for i in keep})
    return m


def evaluate(traces: List[dict], rate: float, seed: int = SEED) -> List[Dict[str, Any]]:
    """Every method, best first (by score, then by data saved)."""
    rows = []
    for name, (desc, _) in METHODS.items():
        kept = apply(traces, name, rate, seed)
        rows.append({"method": name, "description": desc, "kept": kept, **score(traces, kept)})
    rows.sort(key=lambda r: (-round(r["score"], 6), -r["data_saved"], r["method"]))
    return rows


def describe(traces: List[dict]) -> Dict[str, Any]:
    return {
        "traces": len(traces),
        "calls": sum(_calls(t) for t in traces),
        "errors": sum(1 for t in traces if t.get("erroneous")),
        "services": len({_service(t) for t in traces}),
        "endpoints": len({_endpoint(t) for t in traces}),
    }


def sample_view(traces: List[dict], kept: List[int], limit: int = 60) -> List[dict]:
    """The kept traces as the UI's data graph shows them: errors and slow traces first."""
    slow = slow_set(traces)
    order = sorted(kept, key=lambda i: (not traces[i].get("erroneous"), i not in slow, i))
    out = []
    for i in order[:limit]:
        t = traces[i]
        out.append({
            "id": t.get("id"),
            "label": t.get("label"),
            "durationMs": t.get("durationMs"),
            "erroneous": bool(t.get("erroneous")),
            "calls": _calls(t),
            "service": {"label": _service(t)},
            "endpoint": {"label": _endpoint(t)},
        })
    return out

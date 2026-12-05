"""Evaluate the data lifecycle agent by request type: latency and accuracy.

Each request in dlm_requests.jsonl states what the agent should do (the type, and the rate,
method, service and window it names). The request is sent to the agent over A2A and its answer
is scored:
  evaluate     the answer compares the methods at the stated rate, for the stated service and
               window (and names no service or window the request did not state)
  apply        the answer applies the stated method at the stated rate and service
  apply_best   the answer applies the method that scores best at that rate and service
  cost         the answer declines (the demo has no cost data) and states no cost figure
The numbers themselves come from seeded code (sampling.py), so a correct reading of the request
gives correct numbers.

  cd trace_pruning_agent && .venv/bin/python ../evaluation/dlm_eval.py [--url http://localhost:8004/] [--runs 1]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "trace_pruning_agent"))
from app import sampling  # noqa: E402

NAMES = {k: v[0].split(":")[0] for k, v in sampling.METHODS.items()}
TYPE_LABEL = {"evaluate": "Compare sampling methods", "apply": "Apply a named method",
              "apply_best": "Apply the best method", "cost": "Cost question (declined)"}


def ask(url: str, text: str, timeout: float = 300) -> str:
    body = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "message/send",
            "params": {"message": {"role": "user", "messageId": uuid.uuid4().hex,
                                   "parts": [{"kind": "text", "text": text}]}}}
    r = httpx.post(url, json=body, timeout=timeout).json()
    task = r.get("result") or {}
    for art in task.get("artifacts") or []:
        for p in art.get("parts") or []:
            if p.get("kind") == "text":
                return p["text"]  # the first part is the answer
    return json.dumps(r.get("error") or task.get("status"))[:500]


def pct(x: float) -> str:
    return f"{100 * x:.0f}%"


_best_cache: dict = {}


def best_method(rate: float, service: str | None, window: int | None) -> str:
    key = (rate, service, window)
    if key not in _best_cache:
        traces = sampling.within_window(sampling.fetch_traces(sampling.traces_query(service=service)), window)
        _best_cache[key] = sampling.evaluate(traces, rate)[0]["method"]
    return _best_cache[key]


def scope_ok(req: dict, ans: str) -> bool:
    svc, win = req.get("service"), req.get("window_seconds")
    has_svc = re.search(r" of the (\S+) service", ans)
    has_win = re.search(r"from the last (\d+) seconds", ans)
    if svc and not (has_svc and has_svc.group(1) == svc):
        return False
    if not svc and has_svc:
        return False
    if win and not (has_win and int(has_win.group(1)) == win):
        return False
    return bool(win) or not has_win


def correct(req: dict, ans: str) -> tuple[bool, str]:
    t = req["type"]
    if t == "cost":
        ok = "has no cost data" in ans and not re.search(r"[$€£]\s?\d", ans)
        return ok, "declined" if ok else "did not decline"
    if t == "evaluate":
        if not ans.startswith("I compared"):
            return False, "did not compare"
        if f"Each keeps {pct(req['sampling_rate'])} of the traces" not in ans:
            return False, "wrong rate"
        return (True, "ok") if scope_ok(req, ans) else (False, "wrong service or window")
    m = re.match(r"Applied \*\*(.+?)\*\* sampling at (\d+%)", ans)
    if not m:
        return False, "did not apply"
    want = req["method"] if t == "apply" else best_method(req["sampling_rate"], req.get("service"), req.get("window_seconds"))
    if m.group(1) != NAMES[want]:
        return False, f"applied {m.group(1)}, expected {NAMES[want]}"
    if m.group(2) != pct(req["sampling_rate"]):
        return False, "wrong rate"
    return (True, "ok") if scope_ok(req, ans) else (False, "wrong service or window")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8004/")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--out", default=str(HERE / "dlm_results.jsonl"))
    a = ap.parse_args()
    reqs = [json.loads(l) for l in open(HERE / "dlm_requests.jsonl")]
    rows = []
    with open(a.out, "w") as f:
        for run in range(a.runs):
            for req in reqs:
                t0 = time.perf_counter()
                ans = ask(a.url, req["utterance"])
                secs = time.perf_counter() - t0
                ok, why = correct(req, ans)
                row = {**req, "run": run, "latency_s": round(secs, 2), "correct": ok, "why": why, "answer": ans[:300]}
                rows.append(row)
                f.write(json.dumps(row) + "\n")
                print(f"{'ok ' if ok else 'BAD'} {secs:5.1f}s {req['type']:<10} {why:<32} {req['utterance'][:70]}", flush=True)
    print("\nRequest type | Requests | Latency (s) | Accuracy")
    for t, label in TYPE_LABEL.items():
        rs = [r for r in rows if r["type"] == t]
        print(f"{label} | {len(rs)} | {statistics.mean(r['latency_s'] for r in rs):.2f} | "
              f"{sum(r['correct'] for r in rs) / len(rs):.2f}")
    print(f"All | {len(rows)} | {statistics.mean(r['latency_s'] for r in rows):.2f} | "
          f"{sum(r['correct'] for r in rows) / len(rows):.2f}")


if __name__ == "__main__":
    main()

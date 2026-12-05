"""Per-agent figures from the agent-analytics traces (OpenTelemetry spans) recorded during one eval run.
Usage: python3 analytics_report.py <start_utc> <end_utc>   (run from the repo root on the server)
For each agent: requests it handled (one trace per Agent2Agent request), model calls per request,
input and output tokens per request, median seconds per request, and the share of that time spent
waiting on model calls. The orchestrator is grouped by its invocation (one per user request)."""
import json, sys, statistics, collections
from datetime import datetime
start, end = sys.argv[1], sys.argv[2]
dec = json.JSONDecoder()
def spans(f):
    s = open(f).read(); i = 0; out = []
    while True:
        while i < len(s) and s[i].isspace(): i += 1
        if i >= len(s): return out
        o, i = dec.raw_decode(s, i); out.append(o)
def t(x): return datetime.fromisoformat(x.replace("Z", "+00:00")).timestamp()
def dur(o): return t(o["end_time"]) - t(o["start_time"])
def tok(o, *keys):
    a = o.get("attributes") or {}
    for k in keys:
        if k in a: return int(a[k])
    return 0
AGENTS = [  # name, log, model-call span name, root span name
    ("Orchestrator", "a2a_host_agent/logs/analytics/solis_dal_orchestrator.log", "call_llm", "invocation"),
    ("GraphQL query", "graphql_query_agent/logs/analytics/graphql_query_agent_server.log", "chat.completions.create", "a2a.server.request_handlers.jsonrpc_handler.JSONRPCHandler.on_message_send"),
    ("Schema mapping", "schema_mapping_agent/logs/analytics/schema_mapping_agent.log", None, "a2a.server.request_handlers.jsonrpc_handler.JSONRPCHandler.on_message_send"),
    ("Visualization", "dashboard_agent/logs/analytics/dashboard_agent_server.log", None, "a2a.server.request_handlers.jsonrpc_handler.JSONRPCHandler.on_message_send"),
    ("Data lifecycle", "trace_pruning_agent/logs/analytics/trace_pruning_agent_server.log", "openai.chat", "a2a.server.request_handlers.jsonrpc_handler.JSONRPCHandler.on_message_send"),
]
rows = {}
for name, f, llm, root in AGENTS:
    sp = [o for o in spans(f) if start <= o["start_time"] < end]
    by = collections.defaultdict(list)
    for o in sp: by[o["context"]["trace_id"]].append(o)
    reqs = []
    for tid, ss in by.items():
        r = [o for o in ss if o["name"] == root and not o.get("parent_id")]
        if not r: continue
        calls = [o for o in ss if llm and o["name"] == llm]
        kids = collections.defaultdict(float)  # time inside a model-call span spent in tools it called
        for o in ss:
            if o["name"].startswith("execute_tool"): kids[o.get("parent_id")] += dur(o)
        tin = sum(tok(o, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens") for o in calls)
        tout = sum(tok(o, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens") for o in calls)
        if name == "Orchestrator":  # ADK records the total token count under output_tokens
            tout -= tin
        reqs.append({"secs": dur(r[0]), "calls": len(calls), "in": tin, "out": tout,
                     "llm_s": sum(dur(o) - kids[o["context"]["span_id"]] for o in calls),
                     "a2a": sum(o["name"] == "execute_tool send_message" for o in ss)})
    if not reqs: print(name, "no requests"); continue
    med = lambda k: statistics.median(x[k] for x in reqs)
    share = sum(x["llm_s"] for x in reqs) / max(1e-9, sum(x["secs"] for x in reqs))
    rows[name] = dict(n=len(reqs), calls=statistics.mean(x["calls"] for x in reqs) if llm else None,
                      tin=statistics.mean(x["in"] for x in reqs) if llm else None,
                      tout=statistics.mean(x["out"] for x in reqs) if llm else None,
                      med_s=med("secs"), share=share if llm else None,
                      a2a=statistics.mean(x["a2a"] for x in reqs) if name == "Orchestrator" else None,
                      calls_max=max(x["calls"] for x in reqs) if llm else None)
    print(f"{name:15} n={len(reqs):3}", {k: (round(v, 2) if isinstance(v, float) else v) for k, v in rows[name].items()})
json.dump(rows, open(f"analytics_{start[:16].replace(':','')}.json", "w"), indent=1)

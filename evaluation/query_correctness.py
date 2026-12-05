"""Execution-based correctness for the query requests of an eval run.

For each GraphQL query request, run the dataset's reference query and the agent's last query on the
GraphQL server (through the studio's read-only /api/graphql) and compare the results:
  same root field   the agent's query reads at least one root field the reference reads
  result recall     the share of the reference result's scalar values that the agent's result holds
The source of each answer (recorded, partly generated, simulated, generated) comes from the
server's solisDataSource response extension for the reference query's root fields.
    python3 query_correctness.py <comprehensive_evaluation.csv> <out.json>
"""
import csv, json, sys, urllib.request, collections
sys.argv, (src, out) = sys.argv[:1] + ["x"], sys.argv[1:3]
import analyze_run as A
URL = "http://127.0.0.1:8090/api/graphql"

def run(q):
    try:
        req = urllib.request.Request(URL, data=json.dumps({"query": q}).encode(), headers={"Content-Type": "application/json"})
        return json.load(urllib.request.urlopen(req, timeout=60))
    except Exception as e:
        return {"errors": [{"message": str(e)}]}

def leaves(v, acc):
    if isinstance(v, dict): [leaves(x, acc) for x in v.values()]
    elif isinstance(v, list): [leaves(x, acc) for x in v]
    elif v is not None and v != "": acc.add(json.dumps(v, sort_keys=True))
    return acc

rows = [r for r in csv.DictReader(open(src)) if r["task_type"] == "graphql_query_generation"]
results = []
for r in rows:
    ref = r["expected_query"].strip()
    got = A.ran_queries(r["actual_response"])
    agent = got[-1] if got else ""
    R = run(ref); G = run(agent) if agent else {"errors": [{"message": "no query"}]}
    rv = leaves((R.get("data") or {}), set()); gv = leaves((G.get("data") or {}), set())
    src_labels = sorted(set(((R.get("extensions") or {}).get("solisDataSource") or {}).values()))
    want, have = A.root_fields(ref), A.root_fields(agent)
    results.append({"request": r["utterance"][:120], "ref_ok": not R.get("errors") and bool(rv),
                    "agent_ok": bool(agent) and not G.get("errors"), "same_root": bool(want & have),
                    "recall": (len(rv & gv) / len(rv)) if rv else None, "source": "/".join(src_labels) or "none",
                    "ref_roots": sorted(want), "agent_roots": sorted(have)})
json.dump(results, open(out, "w"), indent=1)
n = len(results)
def share(f, xs): return f"{sum(map(f, xs))}/{len(xs)}"
ok = [x for x in results if x["ref_ok"]]
print("requests", n, "| reference runs with data", share(lambda x: x["ref_ok"], results), "| agent query ran", share(lambda x: x["agent_ok"], results))
print("same root field", share(lambda x: x["same_root"], results))
print("recall>=0.5 (of refs with data)", share(lambda x: (x["recall"] or 0) >= 0.5, ok), "| recall==1", share(lambda x: (x["recall"] or 0) == 1, ok))
by = collections.defaultdict(list)
for x in ok: by[x["source"]].append(x)
for k, xs in sorted(by.items()):
    print(f"  source {k:28} n={len(xs):2} same_root {share(lambda x: x['same_root'], xs)} recall>=0.5 {share(lambda x: (x['recall'] or 0) >= 0.5, xs)} mean recall {sum((x['recall'] or 0) for x in xs)/len(xs):.2f}")
for x in results:
    print(f"{x['source'][:20]:20} ref_ok={x['ref_ok']!s:5} same={x['same_root']!s:5} recall={x['recall'] if x['recall'] is None else round(x['recall'],2)} {x['ref_roots']} -> {x['agent_roots']}")

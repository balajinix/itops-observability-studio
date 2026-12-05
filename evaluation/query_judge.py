"""A model judge for the query requests of an eval run: does the GraphQL query, and the data it
returns, answer the request? The judge rates the agent's last query and, as a sanity check of the
judge itself, the dataset's reference query, each between 0 and 1, with scores above one half
counted as answering. Uses the LiteLLM gateway (LITELLM_BASE, LITELLM_KEY_FILE).
    python3 query_judge.py <comprehensive_evaluation.csv> <out.json>
"""
import csv, json, os, re, sys, urllib.request
from pathlib import Path
src, out = sys.argv[1:3]
sys.argv = sys.argv[:1] + ["x"]
import analyze_run as A
JUDGE = os.getenv("JUDGE_MODEL", "azure/mistral-medium-3-5")
GQL = "http://127.0.0.1:8090/api/graphql"
lines = [l.strip() for l in Path(os.environ["LITELLM_KEY_FILE"]).expanduser().read_text().splitlines() if l.strip()]
KEY = lines[lines.index("new") + 1] if "new" in lines else lines[0]
PROMPT = """You judge whether a GraphQL query answers an IT operations engineer's request.
Request: {req}

GraphQL query:
{query}

First part of the data it returned:
{data}

Does this query, with the data it returns, answer the request? Ignore which product or data source
the fields come from if they hold the information asked for. Give a score between 0 and 1, where 1
means it fully answers the request, 0.5 partly, and 0 not at all.
Reply with JSON only, {{"score": <number>, "reason": "<one sentence>"}}."""

def post(url, body, headers=None, timeout=120):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **(headers or {})})
    return json.load(urllib.request.urlopen(req, timeout=timeout))

def judge(req, query):
    if not query.strip(): return {"score": 0.0, "reason": "no query"}
    try: res = post(GQL, {"query": query})
    except Exception as e: res = {"errors": [{"message": str(e)}]}
    data = json.dumps(res.get("data") if not res.get("errors") else {"errors": res["errors"]})[:2500]
    body = {"model": JUDGE, "temperature": 0, "max_tokens": 300,
            "messages": [{"role": "user", "content": PROMPT.format(req=req, query=query[:3000], data=data)}]}
    for _ in range(3):
        try:
            txt = post(os.environ["LITELLM_BASE"].rstrip("/") + "/v1/chat/completions", body, {"Authorization": f"Bearer {KEY}"})["choices"][0]["message"]["content"]
            m = re.search(r"\{.*\}", txt, re.S)
            j = json.loads(m.group(0)); j["score"] = float(j["score"]); return j
        except Exception as e:
            err = str(e)[:200]
    return {"score": None, "reason": "judge failed: " + err}

rows = [r for r in csv.DictReader(open(src)) if r["task_type"] == "graphql_query_generation"]
res = []
for r in rows:
    got = A.ran_queries(r["actual_response"])
    a = judge(r["utterance"], got[-1] if got else "")
    g = judge(r["utterance"], r["expected_query"])
    res.append({"request": r["utterance"], "agent": a, "reference": g})
    json.dump(res, open(out, "w"), indent=1)
    print(len(res), a.get("score"), g.get("score"), flush=True)
ok = lambda k: [x[k]["score"] for x in res if x[k]["score"] is not None]
for k in ("agent", "reference"):
    s = ok(k); print(k, "answers (score > 0.5):", sum(v > 0.5 for v in s), "/", len(s), "mean", round(sum(s) / len(s), 2), flush=True)
print("done", flush=True)

"""Stricter measures for an eval.py run, read from its comprehensive_evaluation.csv.

    python3 analyze_run.py results/<run>/comprehensive_evaluation.csv

For each agent type it reports:
  routed     the orchestrator sent the question to the agent the dataset labels it with;
  produced   that agent returned its own kind of artefact (a GraphQL query that ran, a field
             mapping, a rendered chart, or a cost or sampling answer), not an error or refusal;
  product    (query requests) the query the agent ran asks the same product (concert, instana,
             turbo, itbench, itom, ...) as the dataset's reference query, judged by root fields;
  field      (query requests) it shares at least one root field with the reference query;
  latency    median and 90th percentile seconds per request;
  heuristic  the mean of eval.py's 0-10 heuristic score, kept for comparison only.
"""
import csv
import re
import statistics
import sys
from collections import defaultdict

EXPECTED = {
    "graphql_query_generation": "GraphQL Query Agent",
    "schema_mapping_agent": "GraphQL_Schema_Mapping_Agent",
    "visualization_agent": "Dashboard_Visualization_Agent",
    "trace_pruning_agent": "Trace Pruning Agent",
}
FAILURE = ("Error communicating", "Non-success response", "No chart drawn", "not able to execute",
           "exceeds the limitations", "Request timeout", "HTTP 5", "Connection refused",
           "Connection error", "connection issue", "could not be retrieved",
           # the data lifecycle agent: no cost data in the demo, or the traces could not be read
           "has no cost data", "could not read the traces")


def produced(task: str, text: str) -> bool:
    responses = "\n".join(ln for ln in text.splitlines() if ln.startswith("RESPONSE"))
    if not responses or all(any(f in ln for f in FAILURE) for ln in responses.splitlines()):
        return False
    if task == "graphql_query_generation":
        return "query {" in responses or "query{" in responses
    if task == "schema_mapping_agent":
        return "mapTab" in responses or '\\"properties\\": {\\n' in responses and '\\"properties\\": {}' not in responses
    if task == "visualization_agent":
        return "is shown to the user as an image" in responses
    if task == "trace_pruning_agent":
        # The cost and sampling tools report backend failures inside a normal-looking answer.
        low = text.lower()
        return not any(f.lower() in low for f in FAILURE)
    return False


def root_fields(query: str) -> set:
    """The top-level field names of a GraphQL query text (its first selection set)."""
    q = re.sub(r'"(?:[^"\\]|\\.)*"', '""', query or "")  # drop string contents
    start = q.find("{")
    if start < 0:
        return set()
    names, depth, i = set(), 0, start
    while i < len(q):
        c = q[i]
        if c in "{(":
            depth += 1
        elif c in "})":
            depth -= 1
            if depth == 0:
                break
        elif depth == 1:
            m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*([A-Za-z_][A-Za-z0-9_]*))?", q[i:])
            if m:
                names.add(m.group(2) or m.group(1))  # an alias names the field after the colon
                i += m.end()
                continue
        i += 1
    return {n for n in names if not n.startswith("__")}


def ran_queries(text: str) -> list:
    """The GraphQL query texts an agent sent, as they appear in the RESPONSE lines."""
    unescaped = text.replace("\\\\n", "\n").replace("\\n", "\n").replace('\\"', '"')
    return re.findall(r"(?:query\b[^{]*)?\{\s*\n?\s*[a-z]+_[A-Za-z0-9_]*[\s\S]*?\n\}", unescaped)


def product(field: str) -> str:
    """The product a root field reads: itom_concert_* is Concert, itbench_* is Instana (its
    incidents ServiceNow, its clusters Kubernetes), and so on."""
    f = field.lower()
    if re.match(r"(itbench|itom)_clusters", f):
        return "kubernetes"
    if f.startswith("itbench_incidents"):
        return "servicenow"
    if f.startswith("itbench_"):
        return "instana"
    return re.sub(r"^itom_", "", f).split("_", 1)[0]


def main(path: str) -> None:
    rows = list(csv.DictReader(open(path)))
    by = defaultdict(list)
    for r in rows:
        by[r["task_type"]].append(r)
    print(f"{'agent':28} {'n':>3} {'routed':>7} {'produced':>9} {'product':>8} {'field':>6} {'med s':>6} {'p90 s':>6} {'heur':>5}")
    totals = [0, 0, 0]
    for task, rs in sorted(by.items()):
        exp = EXPECTED.get(task, "")
        routed = sum(exp and exp in r["actual_response"].split("\n", 1)[0] for r in rs)
        made = sum(produced(task, r["actual_response"]) for r in rs)
        prod = field = "     -"
        if task == "graphql_query_generation":
            hits_p = hits_f = 0
            for r in rs:
                want = root_fields(r["expected_query"])
                got = set().union(*[root_fields(q) for q in ran_queries(r["actual_response"])] or [set()])
                hits_p += bool(want and {product(f) for f in want} & {product(f) for f in got})
                hits_f += bool(want & got)
            prod, field = f"{hits_p / len(rs):8.2f}", f"{hits_f / len(rs):6.2f}"
        times = sorted(float(r["total_response_time"]) for r in rs)
        p90 = times[min(len(times) - 1, int(0.9 * len(times)))]
        heur = statistics.mean(float(r["evaluation_score"] or 0) for r in rs)
        print(f"{task:28} {len(rs):3} {routed / len(rs):7.2f} {made / len(rs):9.2f} {prod:>8} {field:>6} "
              f"{statistics.median(times):6.1f} {p90:6.1f} {heur:5.1f}")
        totals = [totals[0] + len(rs), totals[1] + routed, totals[2] + made]
    print(f"{'all':28} {totals[0]:3} {totals[1] / totals[0]:7.2f} {totals[2] / totals[0]:9.2f}")


if __name__ == "__main__":
    main(sys.argv[1])

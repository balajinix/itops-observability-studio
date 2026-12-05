"""Tests for the data lifecycle agent: the sampling methods, the scores, reading requests,
and whole answers against a fake GraphQL API.

    cd trace_pruning_agent && python -m pytest -q tests
"""
import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# The analytics SDK only writes logs; the tests don't need it.
sdk = types.ModuleType("agent_analytics.instrumentation")
sdk.agent_analytics_sdk = types.SimpleNamespace(initialize_logging=lambda **k: None)
sys.modules.setdefault("agent_analytics", types.ModuleType("agent_analytics"))
sys.modules.setdefault("agent_analytics.instrumentation", sdk)

from app import agent, sampling  # noqa: E402


def make_traces(n=400, errors=8, rare=("image-provider",)):
    """n traces over 4 busy services and some rare ones, a few with errors, a long tail of durations."""
    busy = ["load-generator", "load-generator", "load-generator", "flagd", "accounting", "frontend-proxy"]
    out = []
    for i in range(n):
        svc = rare[i % len(rare)] if i % 97 == 5 else busy[i % len(busy)]
        out.append({
            "id": f"t{i}", "label": f"{svc} op{i % 7}", "durationMs": float((i * 37) % 1000),
            "startTime": f"2026-01-01T00:{(i // 60) % 60:02d}:{i % 60:02d}Z",
            "erroneous": i % (n // errors) == 3,
            "service": {"label": svc}, "endpoint": {"label": f"{svc} op{i % 7}"},
            "calls": [{"id": f"c{i}-{k}"} for k in range(1 + i % 9)],
        })
    return out


TRACES = make_traces()


def test_every_method_keeps_the_same_budget_and_is_repeatable():
    for m in sampling.METHODS:
        kept = sampling.apply(TRACES, m, 0.3)
        assert len(kept) == 120
        assert kept == sampling.apply(TRACES, m, 0.3)


def test_error_first_keeps_every_error_and_random_does_not():
    rows = {r["method"]: r for r in sampling.evaluate(TRACES, 0.1)}
    assert rows["error_first"]["errors_kept"] == 1.0
    assert rows["random"]["errors_kept"] < 1.0


def test_every_endpoint_keeps_every_endpoint_when_the_budget_allows():
    rows = {r["method"]: r for r in sampling.evaluate(TRACES, 0.2)}
    assert rows["every_endpoint"]["endpoints_kept"] == 1.0


def test_best_method_comes_first_and_beats_random():
    rows = sampling.evaluate(TRACES, 0.3)
    assert rows[0]["score"] == max(r["score"] for r in rows)
    assert rows[0]["method"] != "random"


def test_scores_are_shares_and_data_saved_matches_calls():
    kept = sampling.apply(TRACES, "random", 0.5)
    s = sampling.score(TRACES, kept)
    for k in ("errors_kept", "slow_kept", "services_kept", "endpoints_kept", "data_saved", "score"):
        assert 0 <= s[k] <= 1
    total = sum(len(t["calls"]) for t in TRACES)
    kept_calls = sum(len(TRACES[i]["calls"]) for i in kept)
    assert s["data_saved"] == pytest.approx(1 - kept_calls / total)


def test_window_keeps_only_recent_traces():
    recent = sampling.within_window(TRACES, 60)
    assert 0 < len(recent) < len(TRACES)


def test_query_names_the_service_and_quotes_it():
    q = sampling.traces_query(100, 'check"out')
    assert q.startswith("query {") and 'serviceLabel: "check\\"out"' in q and "first: 100" in q


@pytest.mark.parametrize("text, want", [
    ("Compare trace sampling methods at a 30% sampling rate", {"action": "evaluate", "sampling_rate": 0.3}),
    ('Evaluate all the sampling methods for the "filename" for sampling rate 0.4 and window 3600',
     {"action": "evaluate", "sampling_rate": 0.4, "window_seconds": 3600}),
    ("Apply the best sampling method", {"action": "apply", "method": "best"}),
    ("apply errors first sampling at 10%", {"action": "apply", "method": "error_first", "sampling_rate": 0.1}),
    ("use head sampling for the flagd service at 0.2",
     {"action": "apply", "method": "random", "service": "flagd", "sampling_rate": 0.2}),
    ("get allocation cost for last 24 hours", {"action": "cost"}),
    ("get cloud cost for last 24 hours", {"action": "cost"}),
    ("hello", {"action": "help"}),
])
def test_rules_read_the_request(text, want):
    plan = agent.read_by_rules(text)
    assert {k: plan[k] for k in want} == want


def test_a_bad_model_plan_falls_back_to_the_rules():
    rules = agent.read_by_rules("compare sampling at 30%")
    plan = agent.clean({"action": "delete", "sampling_rate": 7, "method": "magic", "service": "x; drop"}, rules)
    assert plan["action"] == "evaluate" and plan["sampling_rate"] == 0.07 and plan["method"] is None
    assert plan["service"] is None


def run(text, monkeypatch, traces=TRACES, error=None):
    monkeypatch.delenv("RITS_API_KEY", raising=False)

    def fake_fetch(query):
        if error:
            raise sampling.GraphQLError(error)
        return traces
    monkeypatch.setattr(sampling, "fetch_traces", fake_fetch)
    a = agent.TracePruningAgent()

    async def go():
        return [e async for e in a.process_request(text, "ctx")]
    return asyncio.run(go())[-1]


def test_evaluate_answer_has_table_query_and_data(monkeypatch):
    final = run("Compare trace sampling methods at a 30% sampling rate", monkeypatch)
    text, query, data = final["parts"]
    assert "| Method |" in text and "Recommended:" in text and "Each keeps 30%" in text
    assert query.startswith("Query used:\nquery {") and "itbench_traces" in query
    kept = json.loads(data)["data"]["itbench_traces"]
    assert kept and kept[0]["erroneous"]  # errors are shown first


def test_apply_answer_says_nothing_is_deleted(monkeypatch):
    final = run("apply errors first sampling at 10%", monkeypatch)
    assert "Errors first" in final["content"] and "nothing is deleted" in final["content"]


def test_cost_question_gets_a_clear_answer(monkeypatch):
    final = run("get allocation cost for last 24 hours", monkeypatch)
    assert "no cost data" in final["content"]


def test_file_request_says_it_uses_the_api(monkeypatch):
    final = run('Evaluate all the sampling methods for the "filename" for sampling rate 0.4', monkeypatch)
    assert final["content"].startswith("This demo samples the traces in its GraphQL API")


def test_graphql_failure_is_reported_not_silent(monkeypatch):
    final = run("compare sampling methods", monkeypatch, error="could not reach the GraphQL API")
    assert final["content"].startswith("I could not read the traces")


def test_too_few_traces(monkeypatch):  # none at all, even across every service
    final = run("compare sampling for the ghost service", monkeypatch, traces=[])
    assert "not enough traces" in final["content"]


def test_unknown_service_falls_back_to_every_service(monkeypatch):
    monkeypatch.delenv("RITS_API_KEY", raising=False)
    monkeypatch.setattr(sampling, "fetch_traces", lambda q: [] if "serviceLabel" in q else TRACES)
    a = agent.TracePruningAgent()

    async def go():
        return [e async for e in a.process_request("compare sampling for the ghost service at 30%", "c")]
    final = asyncio.run(go())[-1]
    assert "no traces for a service called ghost" in final["content"] and "| Method |" in final["content"]
    assert "serviceLabel" not in final["parts"][1]


def test_counts_are_singular_when_one():
    assert agent.count(1, "service") == "1 service" and agent.count(2, "service") == "2 services"

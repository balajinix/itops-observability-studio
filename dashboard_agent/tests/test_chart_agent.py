"""Offline tests for src/chart_agent.py. The model calls are stubbed, so nothing reaches a model.

Run from dashboard_agent/:  .venv/bin/python -m pytest -q tests/test_chart_agent.py
"""
import asyncio
import json

import pandas as pd
import pytest

from src import chart_agent as ca

ROWS = [{"category": "Performance Assurance", "count": 9},
        {"category": "Efficiency Improvement", "count": 5},
        {"category": "Compliance", "count": 2}]


def test_inline_csv_and_json_are_read():
    csv = "Show these as a bar chart\ncategory,count\nPerformance Assurance,9\nEfficiency Improvement,5\n"
    assert list(ca.inline_table(csv).columns) == ["category", "count"]
    js = "Chart this: ```json\n" + json.dumps(ROWS) + "\n```"
    assert len(ca.inline_table(js)) == 3
    assert ca.inline_table("Plot the CVE findings per application") is None


def test_graphql_answer_is_flattened_to_its_largest_list():
    answer = {"data": {"itom_turbo_actions": [
        {"uuid": "a1", "severity": "CRITICAL", "target": {"displayName": "web"}, "tags": ["x"]},
        {"uuid": "a2", "severity": "MINOR", "target": {"displayName": "db"}, "tags": []}]}}
    df = ca._table_from_json(answer)
    assert list(df.columns) == ["uuid", "severity", "target.displayName"]  # the list column is dropped


def test_profile_gives_roles():
    df = pd.DataFrame({"t": ["2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z"], "v": [1.0, 2.0], "c": ["a", "b"]})
    assert [c["role"] for c in ca.profile(df)] == ["temporal", "quantitative", "nominal"]


def test_lint_sorts_bars_drops_redundant_colour_and_flattens_labels():
    df = pd.DataFrame(ROWS)
    spec = {"mark": "bar", "encoding": {"x": {"field": "category", "type": "nominal"},
                                        "y": {"field": "count", "type": "quantitative"},
                                        "color": {"field": "category", "type": "nominal"}}}
    out = ca.lint(spec, df, "Actions by category")
    assert out["title"] == "Actions by category"
    assert out["encoding"]["x"]["sort"] == "-y" and "color" not in out["encoding"]
    assert out["encoding"]["x"]["axis"]["labelAngle"] == 0
    assert out["mark"] == {"type": "bar", "color": ca.ACCENT}


def test_lint_keeps_priorities_in_rank_order_with_whole_ticks():
    df = pd.DataFrame({"priority": ["Priority 2", "Priority 1", "Priority 2", "Priority 4", "Priority 3",
                                    "Priority 10"], "cve": list("abcdef")})
    spec = {"mark": "bar", "encoding": {"x": {"field": "priority", "type": "nominal", "sort": "-y"},
                                        "y": {"aggregate": "count", "field": "cve", "type": "quantitative"}}}
    enc = ca.lint(spec, df, "t")["encoding"]
    assert enc["x"]["sort"] == ["Priority 1", "Priority 2", "Priority 3", "Priority 4", "Priority 10"]
    assert enc["y"]["axis"]["tickMinStep"] == 1 and enc["y"]["axis"]["format"] == "d"


def test_ordered_categories_leaves_plain_names_alone():
    assert ca.ordered_categories(["checkout", "cart", "payment"]) is None
    assert ca.ordered_categories(["high", "low", "critical"]) == ["low", "high", "critical"]


def test_lint_averages_a_repeated_category():
    df = pd.DataFrame({"app": ["a", "a", "b"], "score": [60, 80, 50]})
    spec = {"mark": "bar", "encoding": {"x": {"field": "app", "type": "nominal"},
                                        "y": {"field": "score", "type": "quantitative", "title": "Score"}}}
    y = ca.lint(spec, df, "t")["encoding"]["y"]
    assert y["aggregate"] == "mean" and y["title"] == "Mean Score"


def _stub(monkeypatch, replies):
    calls = []

    def chat(model, messages, max_tokens=3000):
        calls.append(model)
        return replies.pop(0)

    monkeypatch.setattr(ca, "chat", chat)
    return calls


@pytest.mark.skipif(ca.vegalite_to_png is None, reason="vl-convert-python not installed")
def test_a_bad_field_is_repaired_and_a_review_triggers_one_revision(monkeypatch):
    bad = {"mark": "bar", "encoding": {"x": {"field": "categry", "type": "nominal"},
                                       "y": {"field": "count", "type": "quantitative"}}}
    good = {"mark": "bar", "encoding": {"x": {"field": "category", "type": "nominal", "sort": "-y"},
                                        "y": {"field": "count", "type": "quantitative"}}}
    calls = _stub(monkeypatch, [
        json.dumps({"charts": [{"title": "Actions by category", "reason": "category and number", "spec": bad}]}),
        json.dumps(good),                                                  # the repair
        json.dumps({"verdict": "revise", "issues": ["axis labels overlap"]}),  # the review
        json.dumps({**good, "encoding": {**good["encoding"],
                    "x": {**good["encoding"]["x"], "axis": {"labelAngle": -30}}}}),  # the revision
    ])
    out = asyncio.run(ca.make_charts("Show action count by category\n```json\n" + json.dumps(ROWS) + "\n```"))
    c = out["charts"][0]
    assert out["source"] == "rows sent with the request"
    assert c["rendered"] and c["repairs"] == 1 and c.get("revised")
    assert c["png"][:8] == b"\x89PNG\r\n\x1a\n"
    assert calls == [ca.CHART_MODEL, ca.CHART_MODEL, ca.CRITIC_MODEL, ca.CHART_MODEL]


@pytest.mark.skipif(ca.vegalite_to_png is None, reason="vl-convert-python not installed")
def test_repairs_stop_after_the_limit(monkeypatch):
    bad = {"mark": "bar", "encoding": {"x": {"field": "nope", "type": "nominal"}}}
    _stub(monkeypatch, [json.dumps({"charts": [{"title": "t", "spec": bad}]})] + [json.dumps(bad)] * ca.MAX_REPAIRS)
    out = asyncio.run(ca.make_charts("chart\n```json\n" + json.dumps(ROWS) + "\n```"))
    c = out["charts"][0]
    assert not c["rendered"] and c["repairs"] == ca.MAX_REPAIRS and "unknown fields" in c["last_error"]

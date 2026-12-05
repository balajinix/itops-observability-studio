"""Tests for the web UI server: turning orchestrator events and agent replies into UI events,
and the HTTP routes against a fake orchestrator.

    cd web && python -m pytest -q tests
agent_replies.json holds one real reply of each kind (chart, query, mapping) from the demo.
"""
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402

REPLIES = json.loads((Path(__file__).parent / "agent_replies.json").read_text())


def test_chart_reply_gives_its_query_chart_and_summary():
    r = server.parse_agent_reply(REPLIES["chart"][0])
    assert r["charts"] and r["charts"][0].endswith(".png")
    assert r["queries"] and r["queries"][0].startswith("query {") and r["queries"][0].endswith("}")
    assert "Drew" in r["summary"] and "vegalite_spec" not in r["summary"]
    assert not r["failed"]


def test_query_reply_gives_the_query_and_its_data():
    r = server.parse_agent_reply(REPLIES["query"][0])
    assert r["queries"], r["summary"][:200]
    assert isinstance(r["data"], dict) and r["data"]
    assert "GraphQL Query" not in r["summary"] and '"data"' not in r["summary"]


def test_mapping_reply_becomes_links():
    r = server.parse_agent_reply(REPLIES["mapping"][0])
    assert r["mapping"] and r["mapping"]["links"]
    link = r["mapping"]["links"][0]
    assert set(link) == {"source", "table", "target", "why"}
    assert "mapTable" not in r["summary"]


def test_failure_text_marks_the_reply_failed():
    r = server.parse_agent_reply("{'kind': 'text', 'text': 'Error communicating with the agent: timeout'}")
    assert r["failed"]


def test_long_lists_are_trimmed_for_the_browser():
    text = "{'kind': 'text', 'text': '" + json.dumps({"data": {"x": [{"id": i} for i in range(1000)]}}) + "'}"
    r = server.parse_agent_reply(text)
    assert len(r["data"]["x"]) == server.MAX_DATA_ITEMS


def test_simplify_pairs_call_and_result_and_keeps_the_answer():
    call = {"author": "o", "timestamp": 1.0, "content": {"parts": [{"functionCall": {
        "id": "call_1" + "x" * 300, "name": "send_message",
        "args": {"agent_name": "GraphQL Query Agent", "task": "list services"}}}]}}
    resp = {"author": "o", "timestamp": 2.0, "content": {"parts": [{"functionResponse": {
        "id": "call_1" + "x" * 300, "name": "send_message", "response": {"result": REPLIES["query"][0]}}}]}}
    text = {"author": "o", "timestamp": 3.0, "partial": False, "content": {"parts": [{"text": "Here they are."}]},
            "actions": {"artifactDelta": {"c.png": 0}}}
    (c,), (r,), (a, ch) = server.simplify(call), server.simplify(resp), server.simplify(text)
    assert c["type"] == "call" and c["agent"] == "GraphQL Query Agent" and len(c["id"]) == 40
    assert r["type"] == "result" and r["id"] == c["id"] and r["queries"]
    assert a == {"type": "answer", "text": "Here they are.", "ts": 3.0}
    assert ch["type"] == "chart" and ch["name"] == "c.png"


def test_partial_text_is_not_an_answer():
    assert server.simplify({"partial": True, "content": {"parts": [{"text": "Here"}]}}) == []


# ---- routes, against a fake orchestrator ------------------------------------------------------

class FakeADK(httpx.MockTransport):
    def __init__(self, events, status=200):
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path.endswith("/run_sse"):
                body = "".join(f"data: {json.dumps(e)}\n\n" for e in events)
                return httpx.Response(status, text=body)
            if "/artifacts/" in req.url.path:
                return httpx.Response(200, json={"inlineData": {"mimeType": "image/png", "data": "iVBORw0KGgo"}})
            return httpx.Response(200, json={"id": "s"})
        super().__init__(handler)


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient

    def use(events, status=200):
        real = httpx.AsyncClient
        monkeypatch.setattr(server.httpx, "AsyncClient",
                            lambda *a, **k: real(transport=FakeADK(events, status), base_url="http://adk"))
        monkeypatch.setattr(server, "ADK_URL", "http://adk")
        return TestClient(server.app)
    return use


def sse(resp):
    return [json.loads(b[5:]) for b in resp.text.split("\n\n") if b.startswith("data:")]


def test_run_streams_ui_events_and_ends_with_done(client):
    c = client([{"content": {"parts": [{"text": "hi"}]}, "partial": False}])
    events = sse(c.post("/api/run", json={"session_id": "web-1", "text": "hello"}))
    assert events[0]["type"] == "answer" and events[-1] == {"done": True}


def test_run_reports_an_orchestrator_error(client):
    c = client([], status=500)
    events = sse(c.post("/api/run", json={"session_id": "web-1", "text": "hello"}))
    assert "500" in events[0]["error"] and events[-1] == {"done": True}


def test_bad_session_ids_and_names_are_refused(client):
    c = client([])
    assert c.post("/api/run", json={"session_id": "../x", "text": "hi"}).status_code == 400
    assert c.get("/api/artifacts/web-1/..%2Fsecret").status_code in (400, 404)


def test_artifact_is_served_as_an_image(client):
    c = client([])
    r = c.get("/api/artifacts/web-1/chart.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")


def test_config_names_the_app_and_no_data_sources(client):
    cfg = client([]).get("/api/config").json()
    assert cfg["app"] and "sources" not in cfg


def test_page_links_carry_versions_and_static_files_revalidate(client):
    c = client([])
    page = c.get("/")
    assert '/static/app.css?v=' in page.text and '/static/app.js?v=' in page.text
    assert page.headers["cache-control"] == "no-cache"
    assert c.get("/static/app.css").headers["cache-control"] == "no-cache"


# ---- the Listen button: /api/narrate, against a fake narration agent ---------------------------

NARRATION = {"jsonrpc": "2.0", "id": "1", "result": {
    "status": {"state": "completed"},
    "artifacts": [{"parts": [
        {"kind": "text", "text": "Kept 24 of 24 errors."},
        {"kind": "file", "file": {"mimeType": "audio/wav", "bytes": "UklGRg=="}},
        {"kind": "data", "data": {"sentences": [{"text": "Kept 24 of 24 errors.", "start": 0, "end": 1.4}],
                                  "check": {"ok": True, "missing": []}}},
    ]}]}}


def narrator(monkeypatch, reply):
    from fastapi.testclient import TestClient
    sent = []

    def handler(req):
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=reply)
    real = httpx.AsyncClient
    monkeypatch.setattr(server.httpx, "AsyncClient",
                        lambda *a, **k: real(transport=httpx.MockTransport(handler)))
    return TestClient(server.app), sent


def test_narrate_returns_audio_words_and_timeline(monkeypatch):
    c, sent = narrator(monkeypatch, NARRATION)
    r = c.post("/api/narrate", json={"text": "Kept **24** of 24 errors."})
    assert r.status_code == 200
    out = r.json()
    assert out["audio"] == "data:audio/wav;base64,UklGRg=="
    assert out["script"] == "Kept 24 of 24 errors." and out["sentences"][0]["end"] == 1.4
    assert sent[0]["method"] == "message/send"
    assert sent[0]["params"]["message"]["parts"][0]["text"] == "Kept **24** of 24 errors."


def test_narrate_passes_on_the_agent_failure(monkeypatch):
    failed = {"jsonrpc": "2.0", "id": "1", "result": {"status": {"state": "failed", "message": {
        "parts": [{"kind": "text", "text": "The story has no prose to read aloud."}]}}}}
    c, _ = narrator(monkeypatch, failed)
    r = c.post("/api/narrate", json={"text": "| a |"})
    assert r.status_code == 502 and "no prose" in r.json()["detail"]
    assert c.post("/api/narrate", json={"text": "  "}).status_code == 400


# ---- dashboards and explain ----------------------------------------------------------------------

def test_chart_reply_keeps_its_spec():
    r = server.parse_agent_reply(REPLIES["chart"][0])
    assert r["specs"] and r["specs"][0]["spec"]["mark"]["type"] == "bar"


def test_dashboard_is_saved_served_and_refuses_mutations(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(server, "DASHBOARD_DIR", tmp_path)
    c = TestClient(server.app)
    r = c.post("/api/dashboards", json={"title": "Actions by type", "queries": ["query { a { b } }"],
                                        "spec": {"mark": "bar"}})
    assert r.status_code == 200
    out = r.json()
    assert out["url"].endswith(f"/dashboards/{out['id']}") and "<iframe" in out["embed"]
    assert c.get(f"/api/dashboards/{out['id']}").json()["queries"] == ["query { a { b } }"]
    page = c.get(f"/dashboards/{out['id']}")
    assert page.status_code == 200 and out["id"] in page.text and "/api/graphql" in page.text
    assert c.post("/api/dashboards", json={"title": "x", "queries": ["mutation { drop }"]}).status_code == 400
    assert c.post("/api/dashboards", json={"title": "x", "queries": []}).status_code == 400
    assert c.get("/dashboards/nope").status_code == 404


def test_graphql_passes_queries_through_and_refuses_mutations(monkeypatch):
    from fastapi.testclient import TestClient
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json={"data": {"a": [1]}})
    real = httpx.AsyncClient
    monkeypatch.setattr(server.httpx, "AsyncClient", lambda *a, **k: real(transport=httpx.MockTransport(handler)))
    c = TestClient(server.app)
    assert c.post("/api/graphql", json={"query": "query { a }"}).json() == {"data": {"a": [1]}}
    assert seen[0]["query"] == "query { a }"
    assert c.post("/api/graphql", json={"query": "mutation { x }"}).status_code == 400


def test_explain_sends_the_view_as_a_data_part(monkeypatch):
    c, sent = narrator(monkeypatch, NARRATION)
    r = c.post("/api/explain", json={"kind": "graph", "title": "Services", "facts": "6 services"})
    assert r.status_code == 200 and r.json()["audio"].startswith("data:audio/wav")
    parts = sent[0]["params"]["message"]["parts"]
    assert parts[1]["kind"] == "data" and parts[1]["data"]["mode"] == "explain" and parts[1]["data"]["facts"] == "6 services"
    assert c.post("/api/explain", json={"kind": "table"}).status_code == 400

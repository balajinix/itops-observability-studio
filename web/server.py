"""Web UI for the ITOps Observability Studio demo.

Serves the single-page UI in static/ and forwards its requests to the ADK orchestrator, so the
browser talks to one origin:

  GET  /api/config                     title and the orchestrator app
  POST /api/sessions                   a new orchestrator session -> {"id": ...}
  POST /api/run                        {"session_id", "text"} -> the orchestrator's events, streamed
                                       as server-sent events and simplified for the UI (simplify)
  GET  /api/artifacts/{session}/{name} a chart an agent drew, as an image
  POST /api/narrate                    {"text"} -> the narration agent's spoken summary of an answer
                                       (audio, words, sentence timings), for the Listen bar
  POST /api/explain                    {"kind", "title", "facts", "session_id"?, "chart"?} -> a spoken
                                       explanation of the chart or data graph on screen
  POST /api/graphql                    {"query"} -> the GraphQL server's answer (read-only queries), so
                                       a dashboard queries through this backend, not the browser
  POST /api/dashboards                 {"title", "queries", "spec"?} -> save the current view as a
                                       dashboard: {"id", "url", "embed"}
  GET  /api/dashboards/{id}            the saved dashboard definition
  GET  /dashboards/{id}                the dashboard page: runs its queries live and draws the view

Run:  ADK_URL=http://127.0.0.1:8080 python web/server.py      (port WEB_PORT, 8090)
"""
from __future__ import annotations

import ast
import base64
import json
import os
import re
import uuid
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
ADK_URL = os.environ.get("ADK_URL", "http://127.0.0.1:8080").rstrip("/")
APP = os.environ.get("ADK_APP", "orchestrator")
USER = os.environ.get("ADK_USER", "web")
NARRATOR_URL = os.environ.get("NARRATOR_URL", "http://127.0.0.1:8005").rstrip("/")
GRAPHQL_URL = os.environ.get("GRAPHQL_URL", "http://127.0.0.1:4000/")
DASHBOARD_DIR = Path(os.environ.get("DASHBOARD_DIR", HERE / "dashboards"))
TITLE = os.environ.get("WEB_TITLE", "ITOps Observability Studio")
SAFE = re.compile(r"^[A-Za-z0-9_.\-]{1,200}$")
MAX_DATA_ITEMS = 200  # list items per list sent to the browser for the data graph

app = FastAPI(title=TITLE, docs_url=None, redoc_url=None)


class _Revalidated(StaticFiles):
    """Static files that the browser must check with the server before reusing, so a redeploy
    is never shown with a stale stylesheet or script. Unchanged files still come back as 304."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", _Revalidated(directory=HERE / "static"), name="static")


def _check(value: str) -> str:
    if not SAFE.match(value):
        raise HTTPException(400, "bad identifier")
    return value


@app.get("/")
def index() -> Response:
    """The page, with each of its own stylesheet and script links carrying the file's modification
    time (?v=...), so a browser fetches a changed file instead of reusing its old copy."""
    html = (HERE / "static" / "index.html").read_text()
    for name in ("app.css", "app.js"):
        version = int((HERE / "static" / name).stat().st_mtime)
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={version}"')
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/api/config")
def config() -> dict:
    return {"title": TITLE, "app": APP}


@app.post("/api/sessions")
async def new_session() -> dict:
    sid = f"web-{uuid.uuid4().hex[:12]}"
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{ADK_URL}/apps/{APP}/users/{USER}/sessions/{sid}", json={})
    if r.status_code >= 300:
        raise HTTPException(502, f"the orchestrator answered {r.status_code}")
    return {"id": sid}


class RunRequest(BaseModel):
    session_id: str
    text: str


@app.post("/api/run")
async def run(req: RunRequest) -> StreamingResponse:
    _check(req.session_id)
    if not req.text.strip():
        raise HTTPException(400, "empty question")
    body = {"app_name": APP, "user_id": USER, "session_id": req.session_id, "streaming": False,
            "new_message": {"role": "user", "parts": [{"text": req.text}]}}

    async def events():
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10)) as c:
                async with c.stream("POST", f"{ADK_URL}/run_sse", json=body) as r:
                    if r.status_code >= 300:
                        msg = (await r.aread()).decode(errors="replace")[:300]
                        yield _sse({"error": f"the orchestrator answered {r.status_code}: {msg}".rstrip(": ")})
                        lines = None
                    else:
                        lines = r.aiter_lines()
                    async for line in lines or _nothing():
                        if not line.startswith("data:"):
                            continue
                        try:
                            event = json.loads(line[5:])
                        except json.JSONDecodeError:
                            continue
                        for e in simplify(event):
                            yield _sse(e)
        except httpx.HTTPError as e:
            yield _sse({"error": f"could not reach the orchestrator ({type(e).__name__})"})
        yield _sse({"done": True})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _nothing():
    return
    yield


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj)}\n\n"


# ---- turning ADK events into UI events -------------------------------------------------------

QUERY_START = re.compile(r"(?:^|\n)\s*((?:query|mutation)\b[^{]*\{|\{\s*\n?\s*[a-z]+_[A-Za-z0-9_]*)")


def simplify(event: dict) -> list[dict]:
    """The UI events in one ADK event:
      call    the orchestrator asks an agent: {agent, task, id}
      result  an agent answered: {agent, id, summary, queries, data, charts, failed}
      tool    any other tool call: {name, args}
      chart   a chart artifact was saved: {name}
      answer  the orchestrator's text to the user: {text}
      error   {error}
    """
    out: list[dict] = []
    ts = event.get("timestamp")
    if event.get("error") or event.get("errorMessage"):
        out.append({"type": "error", "error": str(event.get("errorMessage") or event.get("error"))[:500]})
    for part in (event.get("content") or {}).get("parts") or []:
        call = part.get("functionCall")
        resp = part.get("functionResponse")
        if call:
            args = call.get("args") or {}
            if call.get("name") == "send_message":
                out.append({"type": "call", "id": _id(call.get("id")), "agent": args.get("agent_name"),
                            "task": args.get("task"), "ts": ts})
            else:
                out.append({"type": "tool", "id": _id(call.get("id")), "name": call.get("name"),
                            "args": args, "ts": ts})
        elif resp:
            result = (resp.get("response") or {}).get("result", resp.get("response"))
            out.append({"type": "result", "id": _id(resp.get("id")), "name": resp.get("name"),
                        **parse_agent_reply(result), "ts": ts})
        elif part.get("text") and not event.get("partial") and event.get("author") != "user":
            out.append({"type": "answer", "text": part["text"], "ts": ts})
    for name in ((event.get("actions") or {}).get("artifactDelta") or {}):
        out.append({"type": "chart", "name": name, "ts": ts})
    return out


def _id(call_id) -> str:
    """ADK call ids can carry a long signature; the first part is enough to pair call and result."""
    return str(call_id or "")[:40]


def parse_agent_reply(result) -> dict:
    """An agent's reply, as send_message returns it: one Python-repr'd part per line, such as
    {'kind': 'text', 'text': ...}, or a note that a chart was shown. Pulls out the GraphQL
    queries, the data they returned, the charts, and a short summary."""
    text = result if isinstance(result, str) else json.dumps(result)
    texts, charts = [], []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^\[(.+?) is shown to the user as an image\]$", line)
        if m:
            charts.append(m.group(1))
            continue
        if line.startswith("{'") or line.startswith('{"'):
            try:
                part = ast.literal_eval(line)
                if isinstance(part, dict):
                    if part.get("kind") == "text" and isinstance(part.get("text"), str):
                        texts.append(part["text"])
                    continue
            except (ValueError, SyntaxError):
                pass
        texts.append(line)
    queries, data, notes, mapping, specs = [], None, [], None, []
    for t in texts:
        stripped = t.strip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
                if isinstance(obj, dict) and isinstance(obj.get("data"), dict):
                    data = _trim(obj["data"])
                elif isinstance(obj, dict) and isinstance(obj.get("properties"), dict):
                    mapping = _mapping(obj)
                elif isinstance(obj, dict) and isinstance(obj.get("vegalite_spec"), dict):
                    specs.append({"title": obj.get("title") or "", "spec": obj["vegalite_spec"]})
                continue  # a chart spec or other JSON: not shown as text
            except json.JSONDecodeError:
                pass
        q = QUERY_START.search(t)
        if q:
            queries.append(_balanced(t[q.start(1):]))
            before = t[: q.start(1)].replace("Query used:", "").strip()
            if before:
                notes.append(before)
        elif stripped not in ("GraphQL Query", "Query generated"):
            notes.append(stripped)
    summary = "\n".join(notes).strip()
    failed = bool(re.search(r"Error communicating|Non-success response|No chart drawn|Request timeout|"
                            r"Connection (refused|error)|not able to execute", summary))
    return {"summary": summary[:4000], "queries": queries, "data": data, "charts": charts, "failed": failed,
            "mapping": mapping, "specs": specs}


def _mapping(obj: dict) -> dict:
    """A schema mapping reply ({name, properties: {source field: [{mapTable, mapProperty,
    justification}]}}) as a flat list of links."""
    links = []
    for source, targets in obj["properties"].items():
        for t in targets if isinstance(targets, list) else [targets]:
            if isinstance(t, dict) and t.get("mapProperty"):
                links.append({"source": source, "table": t.get("mapTable"), "target": t.get("mapProperty"),
                              "why": str(t.get("justification") or "")[:400]})
    return {"name": obj.get("name"), "links": links[:300]}


def _balanced(text: str) -> str:
    """The query at the start of text, up to its closing brace."""
    depth, seen = 0, False
    for i, c in enumerate(text):
        if c == "{":
            depth, seen = depth + 1, True
        elif c == "}":
            depth -= 1
            if seen and depth == 0:
                return text[: i + 1]
    return text


def _trim(value, depth: int = 0):
    """Data for the browser: long lists cut to MAX_DATA_ITEMS, very deep nesting cut off."""
    if depth > 8:
        return None
    if isinstance(value, list):
        return [_trim(v, depth + 1) for v in value[:MAX_DATA_ITEMS]]
    if isinstance(value, dict):
        return {k: _trim(v, depth + 1) for k, v in value.items()}
    return value


@app.get("/api/artifacts/{session_id}/{name}")
async def artifact(session_id: str, name: str) -> Response:
    _check(session_id)
    _check(name)
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get(f"{ADK_URL}/apps/{APP}/users/{USER}/sessions/{session_id}/artifacts/{name}")
    if r.status_code != 200:
        raise HTTPException(404, "no such artifact")
    part = r.json().get("inlineData") or {}
    data = part.get("data") or ""
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return Response(raw, media_type=part.get("mimeType") or "image/png",
                    headers={"Cache-Control": "private, max-age=3600"})


# ---- dashboards: the backend-for-frontend use case ---------------------------------------------
# A dashboard is the current view saved as its GraphQL queries plus, for a chart, the chart
# agent's Vega-Lite spec. Its page runs the queries through /api/graphql each time it loads, so
# the view stays current without asking the agents again, and it can be embedded in any page.

class GraphQLRequest(BaseModel):
    query: str
    variables: dict | None = None


@app.post("/api/graphql")
async def graphql(req: GraphQLRequest) -> Response:
    if re.search(r"^\s*(mutation|subscription)\b", req.query, re.I):
        raise HTTPException(400, "only queries are allowed")
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(GRAPHQL_URL, json={"query": req.query, "variables": req.variables or {}})
    except httpx.HTTPError as e:
        raise HTTPException(502, f"could not reach the GraphQL server ({type(e).__name__})")
    return Response(r.content, status_code=r.status_code, media_type="application/json")


class DashboardRequest(BaseModel):
    title: str
    queries: list[str]
    spec: dict | None = None


@app.post("/api/dashboards")
async def save_dashboard(req: DashboardRequest, request: Request) -> dict:
    queries = [q for q in req.queries if q.strip()][:5]
    if not queries:
        raise HTTPException(400, "this view has no GraphQL query to save")
    if any(re.search(r"^\s*(mutation|subscription)\b", q, re.I) for q in queries):
        raise HTTPException(400, "only queries are allowed")
    did = uuid.uuid4().hex[:10]
    DASHBOARD_DIR.mkdir(parents=True, exist_ok=True)
    (DASHBOARD_DIR / f"{did}.json").write_text(json.dumps(
        {"id": did, "title": req.title[:200], "queries": queries, "spec": req.spec}, indent=2))
    url = f"{str(request.base_url).rstrip('/')}/dashboards/{did}"
    return {"id": did, "url": url,
            "embed": f'<iframe src="{url}" width="720" height="460" style="border:0" title="{_attr(req.title)}"></iframe>'}


def _attr(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")[:200]


@app.get("/api/dashboards/{did}")
def dashboard_definition(did: str) -> dict:
    _check(did)
    f = DASHBOARD_DIR / f"{did}.json"
    if not f.exists():
        raise HTTPException(404, "no such dashboard")
    return json.loads(f.read_text())


@app.get("/dashboards/{did}")
def dashboard_page(did: str) -> Response:
    _check(did)
    if not (DASHBOARD_DIR / f"{did}.json").exists():
        raise HTTPException(404, "no such dashboard")
    html = (HERE / "static" / "dashboard.html").read_text().replace("__DASHBOARD_ID__", did)
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


# ---- reading a story aloud -------------------------------------------------------------------

class NarrateRequest(BaseModel):
    text: str


@app.post("/api/narrate")
async def narrate(req: NarrateRequest) -> dict:
    """Send a story to the narration agent (A2A message/send) and return what the page needs to
    play it: the spoken words, the audio as a data URL, and each sentence's time in the audio."""
    if not req.text.strip():
        raise HTTPException(400, "nothing to read aloud")
    return await _ask_narrator([{"kind": "text", "text": req.text}])


async def _ask_narrator(parts: list) -> dict:
    body = {"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": "message/send",
            "params": {"message": {"role": "user", "messageId": uuid.uuid4().hex, "parts": parts}}}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=5)) as c:
            r = await c.post(NARRATOR_URL + "/", json=body)
    except httpx.HTTPError as e:
        raise HTTPException(502, f"could not reach the narration agent ({type(e).__name__})")
    return parse_narration(r.json())


class ExplainRequest(BaseModel):
    kind: str                  # "chart" or "graph"
    title: str = ""
    facts: str = ""            # what the page knows: the question, the answer, counts in the graph
    session_id: str | None = None
    chart: str | None = None   # the chart artifact's name, for a chart


@app.post("/api/explain")
async def explain(req: ExplainRequest) -> dict:
    """Chart to speech: the narration agent explains the view in one or two sentences. For a
    chart it is given the image as well as the facts, and it may only state numbers the facts
    state."""
    if req.kind not in ("chart", "graph"):
        raise HTTPException(400, "kind must be chart or graph")
    data = {"mode": "explain", "kind": req.kind, "title": req.title[:300], "facts": req.facts[:8000]}
    if req.kind == "chart" and req.session_id and req.chart:
        _check(req.session_id)
        _check(req.chart)
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.get(f"{ADK_URL}/apps/{APP}/users/{USER}/sessions/{req.session_id}/artifacts/{req.chart}")
        if r.status_code == 200:
            part = r.json().get("inlineData") or {}
            raw = (part.get("data") or "")
            data["image_b64"] = base64.b64encode(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))).decode()
    return await _ask_narrator([{"kind": "text", "text": req.title or "Explain this view"},
                                {"kind": "data", "data": data}])


def parse_narration(reply: dict) -> dict:
    if reply.get("error"):
        raise HTTPException(502, str(reply["error"].get("message") or reply["error"]))
    task = reply.get("result") or {}
    if (task.get("status") or {}).get("state") != "completed":
        parts = ((task.get("status") or {}).get("message") or {}).get("parts") or []
        raise HTTPException(502, " ".join(p.get("text", "") for p in parts) or "the narration failed")
    out = {"script": "", "audio": None, "agent": "Narration Agent"}
    for art in task.get("artifacts") or []:
        for p in art.get("parts") or []:
            if p.get("kind") == "text":
                out["script"] = p.get("text", "")
            elif p.get("kind") == "file":
                f = p.get("file") or {}
                out["audio"] = f"data:{f.get('mimeType') or 'audio/wav'};base64,{f.get('bytes', '')}"
            elif p.get("kind") == "data":
                out.update(p.get("data") or {})
    if not out["audio"]:
        raise HTTPException(502, "the narration agent returned no audio")
    return out


if __name__ == "__main__":
    uvicorn.run(app, host=os.environ.get("WEB_HOST", "0.0.0.0"), port=int(os.environ.get("WEB_PORT", "8090")))

"""The chart agent's pipeline: data in, rendered and checked charts out.

1. Get data. Rows sent with the request (CSV or JSON) come first. Otherwise the agent asks
   the GraphQL query agent for the data and flattens its answer into a table, so any
   question becomes "query, then chart". The old fixed CSV files are the last resort.
2. Profile the table (each column's role: time, number or category) and drop columns that
   are mostly empty. Wide tables go to the model to pick the columns the request needs.
3. Ask the model for Vega-Lite specifications, choosing the chart type from the data's shape.
4. Render and repair. Every specification is checked against the table's columns and
   rendered to PNG. A failure goes back to the model with the error, at most MAX_REPAIRS
   times, the same pattern as the query agent's GraphQL repair loop.
5. Look and revise. A vision model looks at each rendered PNG and either accepts it or names
   its problems, and the agent revises the specification once.

Every model call goes through watsonx chat and is counted in CALLS, so a run can report its
budget. Models are set by CHART_MODEL and CHART_CRITIC_MODEL.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import uuid
from collections import Counter
from typing import Any

import httpx
import pandas as pd

try:
    from vl_convert import vegalite_to_png
except ImportError:  # rendering is then reported as an error for every chart
    vegalite_to_png = None

CHART_MODEL = os.getenv("CHART_MODEL", "meta-llama/llama-3-3-70b-instruct")
CRITIC_MODEL = os.getenv("CHART_CRITIC_MODEL", "mistralai/mistral-small-3-1-24b-instruct-2503")
QUERY_AGENT_URL = os.getenv("GRAPHQL_AGENT_URL", "http://localhost:8001/")
MAX_REPAIRS = int(os.getenv("CHART_MAX_REPAIRS", "2"))
MAX_CHARTS = int(os.getenv("CHART_MAX_CHARTS", "5"))
CRITIQUE = os.getenv("CHART_CRITIQUE", "1") != "0"
MAX_ROWS = 5000

CALLS: Counter = Counter()  # model id -> calls made by this process


# ---------------------------------------------------------------- model calls

_models: dict[str, Any] = {}


def _model(model_id: str):
    from ibm_watsonx_ai import Credentials
    from ibm_watsonx_ai.foundation_models import ModelInference

    if model_id not in _models:
        _models[model_id] = ModelInference(
            model_id=model_id,
            credentials=Credentials(url=os.getenv("WATSONX_URL", "https://us-south.ml.cloud.ibm.com"),
                                    api_key=os.environ["WATSONX_APIKEY"]),
            project_id=os.environ["WATSONX_PROJECT_ID"],
        )
    return _models[model_id]


def chat(model_id: str, messages: list[dict], max_tokens: int = 3000) -> str:
    """One watsonx chat call. The output limit must be passed per call: a limit set when the
    model object is created does not reach chat, which then stops at its short default."""
    CALLS[model_id] += 1
    if "/" in model_id and model_id.split("/")[0] in ("vertex_ai", "gemini", "openai", "anthropic"):
        # A LiteLLM model name (for example vertex_ai/gemini-3.5-flash) instead of watsonx
        import litellm
        out = litellm.completion(model=model_id, messages=messages, max_tokens=max_tokens, temperature=0)
        return out.choices[0].message.content or ""
    out = _model(model_id).chat(messages=messages, params={"max_tokens": max_tokens, "temperature": 0})
    return out["choices"][0]["message"].get("content") or ""


def _json_from(text: str) -> Any:
    """The first JSON object or array in a model's reply."""
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    body = fenced.group(1) if fenced else text
    start = min([i for i in (body.find("{"), body.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("no JSON in the reply")
    return json.JSONDecoder().raw_decode(body[start:])[0]


# ---------------------------------------------------------------- data

def _table_from_json(obj: Any) -> pd.DataFrame | None:
    """The largest list of records anywhere in a JSON value, as a flat table."""
    best: list = []

    def walk(v):
        nonlocal best
        if isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            if len(v) > len(best):
                best = v
            for x in v:
                walk(x)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(obj)
    if not best:
        return None
    df = pd.json_normalize(best, sep=".")
    # Nested lists cannot be charted directly; keep scalar columns only.
    keep = [c for c in df.columns if not df[c].map(lambda x: isinstance(x, (list, dict))).any()]
    return df[keep] if keep else None


def inline_table(text: str) -> pd.DataFrame | None:
    """Rows sent with the request, as a CSV block or JSON."""
    fenced = re.findall(r"```(?:csv|json)?\s*(.*?)```", text, re.S)
    candidates = fenced + [text[text.find("["):]] if "[" in text else fenced
    for block in candidates:
        block = block.strip()
        if block[:1] in "[{":
            try:
                df = _table_from_json(json.JSONDecoder().raw_decode(block)[0])
                if df is not None and len(df):
                    return df
            except ValueError:
                pass
    lines = [ln for ln in text.splitlines() if ln.count(",") >= 1]
    if len(lines) >= 3 and len({ln.count(",") for ln in lines}) == 1:
        try:
            return pd.read_csv(io.StringIO("\n".join(lines)))
        except Exception:
            return None
    return None


async def fetch_from_query_agent(request: str) -> tuple[pd.DataFrame | None, str]:
    """Ask the GraphQL query agent for the data behind a chart request."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": {"message": {
        "role": "user", "messageId": str(uuid.uuid4()),
        "parts": [{"kind": "text", "text":
            f"Fetch the rows needed to draw this chart: {request}\n"
            "Return every matching row. Do not filter on a field the chart groups or compares by "
            "(for example, 'by severity' means include every severity); filter only on a value the "
            "request names. Include the fields to group by and the numbers to plot."}]}}}
    async with httpx.AsyncClient(timeout=300) as client:
        r = await client.post(QUERY_AGENT_URL, json=body)
    result = r.json().get("result", {})
    arts = {a.get("name"): a["parts"][0].get("text", "") for a in result.get("artifacts", []) if a.get("parts")}
    query = arts.get("graphql_query", "")
    try:
        return _table_from_json(json.loads(arts.get("query_result") or "{}")), query
    except ValueError:
        return None, query


def profile(df: pd.DataFrame) -> list[dict]:
    cols = []
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_numeric_dtype(s):
            role = "quantitative"
        elif pd.api.types.is_datetime64_any_dtype(s) or _looks_temporal(s):
            role = "temporal"
        else:
            role = "nominal"
        cols.append({"name": c, "role": role, "distinct": int(s.nunique()),
                     "examples": [str(v) for v in s.dropna().unique()[:3]]})
    return cols


def _looks_temporal(s: pd.Series) -> bool:
    if s.dtype != object:
        return False
    sample = s.dropna().astype(str).head(20)
    if sample.empty or not sample.str.match(r"^\d{4}-\d{2}-\d{2}").all():
        return False
    return True


def prepare(df: pd.DataFrame, request: str) -> pd.DataFrame:
    """Drop columns more than half empty, and let the model pick columns from wide tables."""
    df = df.loc[:, df.isna().mean() <= 0.5].head(MAX_ROWS)
    if df.shape[1] > 8:
        reply = chat(CHART_MODEL, [{"role": "user", "content":
            "Pick the columns needed to answer the chart request, and drop redundant ones.\n"
            f"Request: {request}\nColumns: {json.dumps(profile(df))}\n"
            'Answer with a JSON list of column names only.'}], max_tokens=500)
        try:
            keep = [c for c in _json_from(reply) if c in df.columns]
            if keep:
                df = df[keep]
        except ValueError:
            pass
    return df


# ---------------------------------------------------------------- specs

RULES = """Choose each chart type from the shape of the data:
- a time column and a number: line chart (area for a running total), time on x;
- a category and a number: bar chart, sorted by the number, aggregate when a category repeats;
- two numbers: scatter plot (mark point), with a category as color if there is one;
- part of a whole with at most six categories: pie chart (mark arc with theta and color);
- two categories and a number: heatmap (mark rect) or grouped bars (xOffset) or stacked bars;
- counts of a category: bar chart with aggregate count.
Use only the listed column names, exactly as written, with the right type
(temporal, quantitative, nominal or ordinal). Give every axis a readable title.
Set width 400 and height 250. Do not include a "data" key."""


def propose(df: pd.DataFrame, request: str, empty: list | None = None) -> list[dict]:
    note = (f"These fields came back with no values and were dropped: {empty}. If the request needs "
            'them, answer {"charts": []} rather than charting something else.\n') if empty else ""
    reply = chat(CHART_MODEL, [{"role": "user", "content":
        f"You write Vega-Lite 5 specifications for site reliability engineers.\n{RULES}\n\n"
        f"Request: {request}\nTable with {len(df)} rows. Columns: {json.dumps(profile(df))}\n{note}\n"
        f"Answer with JSON only: {{\"charts\": [{{\"title\": ..., \"reason\": ..., \"spec\": {{...}}}}]}}. "
        f"Give one chart for a specific request and up to {MAX_CHARTS} for a broad one."}])
    try:
        charts = _json_from(reply)
        charts = charts.get("charts", []) if isinstance(charts, dict) else charts
    except ValueError:
        return []
    return [c for c in charts if isinstance(c, dict) and isinstance(c.get("spec"), dict)][:MAX_CHARTS]


def _fields(v: Any) -> set[str]:
    out = set()
    if isinstance(v, dict):
        for k, x in v.items():
            if k == "field" and isinstance(x, str):
                out.add(x)
            else:
                out |= _fields(x)
    elif isinstance(v, list):
        for x in v:
            out |= _fields(x)
    return out


def _derived(spec: dict) -> set[str]:
    """Fields that the spec's own transforms create."""
    names = set()
    for t in spec.get("transform", []) or []:
        if isinstance(t, dict):
            for k in ("as",):
                if isinstance(t.get(k), str):
                    names.add(t[k])
            for agg in t.get("aggregate", []) or []:
                if isinstance(agg, dict) and agg.get("as"):
                    names.add(agg["as"])
    return names


ACCENT = "#0F62FE"

LEVELS = ["info", "informational", "low", "minor", "medium", "moderate", "warning", "high", "major",
          "serious", "critical", "fatal"]
_NUMBERED = re.compile(r"^\D*?(\d+(?:\.\d+)?)\D*$")


def ordered_categories(labels) -> list | None:
    """The labels in their natural order when they name ranks (Priority 1, P2, Sev 3, 10) or
    levels (low, medium, high, critical), else None. Such categories read in rank order, not by
    bar height."""
    labels = [str(v) for v in labels]
    if len(labels) < 2:
        return None
    nums = [_NUMBERED.match(v.strip()) for v in labels]
    stems = {re.sub(r"[\d.]+", "", v).strip().lower() for v in labels}
    if all(nums) and len(stems) == 1:
        return sorted(labels, key=lambda v: float(_NUMBERED.match(v.strip()).group(1)))
    if all(v.strip().lower() in LEVELS for v in labels):
        return sorted(labels, key=lambda v: LEVELS.index(v.strip().lower()))
    return None


def _whole(enc: dict, df: pd.DataFrame) -> bool:
    """A count, or a sum, maximum or minimum of whole numbers, is itself a whole number."""
    agg, f = enc.get("aggregate"), enc.get("field")
    if agg == "count":
        return True
    if f in df.columns and agg in (None, "sum", "max", "min"):
        col = pd.to_numeric(df[f], errors="coerce").dropna()
        return len(col) > 0 and bool((col == col.round()).all())
    return False


def lint(spec: dict, df: pd.DataFrame, title: str) -> dict:
    """House style, applied without a model call: a title, sorted bars, no colour that only
    repeats an axis, flat labels when they fit, and one accent colour for single-series marks."""
    spec = json.loads(json.dumps(spec))
    spec.setdefault("title", title)
    enc = spec.get("encoding") or {}
    mark = spec.get("mark")
    mtype = mark.get("type") if isinstance(mark, dict) else mark
    x, y, color = enc.get("x") or {}, enc.get("y") or {}, enc.get("color") or {}
    if color.get("field") and color.get("field") in (x.get("field"), y.get("field")):
        enc.pop("color")
        color = {}
    if mtype in ("bar", "line", "area"):
        # A category or time that repeats would silently stack or zigzag: average it instead.
        for cat, val in ((x, y), (y, x)):
            f = cat.get("field")
            if (f in df.columns and df[f].duplicated().any() and val.get("type") == "quantitative"
                    and val.get("field") and not val.get("aggregate") and cat.get("type") != "quantitative"):
                val["aggregate"] = "mean"
                val["title"] = f"Mean {val.get('title') or val['field']}"
    if mtype == "bar":
        quant = lambda e: e.get("type") == "quantitative" or e.get("aggregate")  # noqa: E731
        if x.get("type") in ("nominal", "ordinal") and quant(y) and "sort" not in x:
            x["sort"] = "-y"
        elif y.get("type") in ("nominal", "ordinal") and quant(x) and "sort" not in y:
            y["sort"] = "-x"
    # Ranked categories (priorities, severities) keep their rank order, and whole-number values
    # get whole-number ticks, never 0.5.
    for cat, val in ((x, y), (y, x)):
        if cat.get("type") in ("nominal", "ordinal") and cat.get("field") in df.columns:
            order = ordered_categories(df[cat["field"]].dropna().astype(str).unique())
            if order:
                cat["sort"] = order
        if val.get("type") == "quantitative" and _whole(val, df):
            val.setdefault("axis", {}).update({"tickMinStep": 1, "format": "d"})
    if x.get("type") in ("nominal", "ordinal") and x.get("field") in df.columns:
        labels = df[x["field"]].dropna().astype(str).unique()
        # About 7 pixels a character across a 400-pixel axis: flat labels fit when the
        # categories' total label length stays under about 60 characters.
        if len(labels) <= 10 and len(labels) * max((len(v) for v in labels), default=0) <= 66:
            x.setdefault("axis", {}).setdefault("labelAngle", 0)
    if not color and mtype in ("bar", "line", "area", "point", "rect", "tick"):
        spec["mark"] = {**(mark if isinstance(mark, dict) else {"type": mtype}), "color": ACCENT}
    return spec


def render(spec: dict, df: pd.DataFrame) -> bytes:
    """Check the spec's fields against the table, attach the rows and render a PNG."""
    if vegalite_to_png is None:
        raise RuntimeError("the renderer (vl-convert-python) is not installed")
    unknown = _fields(spec.get("encoding", {})) - set(df.columns) - _derived(spec)
    if unknown:
        raise ValueError(f"unknown fields {sorted(unknown)}; the columns are {list(df.columns)}")
    full = {**spec, "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"values": json.loads(df.to_json(orient="records", date_format="iso"))}}
    if full.get("mark") == "pie":
        full["mark"] = "arc"
    return vegalite_to_png(full, scale=2)


def repair(spec: dict, error: str, df: pd.DataFrame, request: str) -> dict | None:
    reply = chat(CHART_MODEL, [{"role": "user", "content":
        f"This Vega-Lite 5 specification failed.\nError: {error}\nRequest: {request}\n"
        f"Columns: {json.dumps(profile(df))}\nSpecification: {json.dumps(spec)}\n{RULES}\n"
        "Answer with the corrected specification as JSON only."}])
    try:
        fixed = _json_from(reply)
        return fixed.get("spec", fixed) if isinstance(fixed, dict) else None
    except ValueError:
        return None


def critique(png: bytes, title: str, request: str) -> dict:
    """A vision model looks at the rendered chart."""
    image = "data:image/png;base64," + base64.b64encode(png).decode()
    reply = chat(CRITIC_MODEL, [{"role": "user", "content": [
        {"type": "text", "text":
            f"A site reliability engineer asked: {request}\nThis chart is titled: {title}\n"
            "Review it strictly, as an editor would before it goes into an incident report. Check that "
            "it answers the request with a suitable chart type, has a clear title and axis titles, has "
            "readable labels with nothing clipped or overlapping, orders bars by value, uses colour only "
            "when colour carries meaning, and has sensible scales. Say revise if any check fails. "
            'Answer with JSON only: {"verdict": "good" or "revise", "issues": [short strings]}.'},
        {"type": "image_url", "image_url": {"url": image}}]}], max_tokens=400)
    try:
        out = _json_from(reply)
        return out if isinstance(out, dict) else {"verdict": "good", "issues": []}
    except ValueError:
        return {"verdict": "good", "issues": [], "unparsed": reply[:200]}


def build_chart(item: dict, df: pd.DataFrame, request: str) -> dict:
    spec, title = item["spec"], item.get("title") or item["spec"].get("title") or "Chart"
    record = {"title": title, "reason": item.get("reason", ""), "repairs": 0, "rendered": False}
    png = None
    for attempt in range(MAX_REPAIRS + 1):
        try:
            spec = lint(spec, df, title)
            png = render(spec, df)
            break
        except Exception as e:  # noqa: BLE001 - any render failure is fed back to the model
            record["last_error"] = str(e)[:300]
            if attempt == MAX_REPAIRS:
                break
            fixed = repair(spec, str(e)[:1500], df, request)
            record["repairs"] += 1
            if not fixed:
                break
            spec = fixed
    if png is None:
        record["spec"] = spec
        return record
    record.update(rendered=True, spec=spec)
    if CRITIQUE:
        verdict = critique(png, title, request)
        record["critique"] = verdict
        if verdict.get("verdict") == "revise" and verdict.get("issues"):
            revised = repair(spec, "A reviewer looked at the rendered chart and found: "
                             + "; ".join(map(str, verdict["issues"]))[:1500], df, request)
            if revised:
                try:
                    revised = lint(revised, df, title)
                    png, spec = render(revised, df), revised
                    record.update(revised=True, spec=spec)
                except Exception as e:  # noqa: BLE001 - keep the accepted first version
                    record["revision_error"] = str(e)[:300]
    record["png"] = png
    return record


async def make_charts(request: str, fallback_csv: str | None = None) -> dict:
    """The whole pipeline. Returns the charts and where the data came from."""
    df, source, query = inline_table(request), "rows sent with the request", ""
    if df is None:
        try:
            df, query = await fetch_from_query_agent(request)
            source = "the GraphQL query agent"
        except Exception as e:  # noqa: BLE001 - fall back to the bundled files
            source = f"none (query agent failed: {e})"
    if (df is None or df.empty) and fallback_csv:
        df, source = pd.read_csv(fallback_csv), os.path.basename(fallback_csv)
    if df is None or df.empty:
        return {"charts": [], "source": source, "query": query, "error": "no data to chart"}
    empty = [c for c in df.columns if df[c].isna().mean() > 0.5]
    df = prepare(df, request)
    if df.empty or df.shape[1] == 0:
        return {"charts": [], "source": source, "query": query,
                "error": f"the data has no values in {empty}" if empty else "no data to chart"}
    proposals = propose(df, request, empty)
    if not proposals and empty:
        return {"charts": [], "source": source, "query": query,
                "error": f"the data has no values in {empty}, which the request needs"}
    charts = [build_chart(p, df, request) for p in proposals]
    return {"charts": charts, "source": source, "query": query, "rows": len(df),
            "columns": list(df.columns), "proposed": len(proposals), "empty_columns": empty}

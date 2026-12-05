"""The data lifecycle agent: reduces stored trace data by sampling, without losing what matters.

It reads the traces through the demo's GraphQL API (itbench_traces), compares sampling
methods on them at the requested rate, recommends the best, and applies one on request.

The language model only reads the request: which action, what rate, which service, which
method. The sampling, the scores and every number in the answer come from sampling.py, so
they are exact and repeatable. If the model is unavailable or answers badly, a rule-based
reader takes over, so the agent always answers.

Earlier versions read costs from Kubecost and sampled trace files on a remote service. Neither
exists in the demo, so cost questions get a clear answer saying so.
"""
import asyncio
import json
import logging
import os
import re
from typing import Any, AsyncGenerator, Dict, List, Optional

from agent_analytics.instrumentation import agent_analytics_sdk

agent_analytics_sdk.initialize_logging(logs_dir_path="./logs/analytics", log_filename="trace_pruning_agent")

from . import sampling  # noqa: E402

logger = logging.getLogger(__name__)

MODEL_NAME = os.getenv("DLM_AGENT_LLM_MODEL", "meta-llama/llama-3-3-70b-instruct")
LLM_TIMEOUT_S = float(os.getenv("DLM_AGENT_LLM_TIMEOUT", "30"))
DATA_ITEMS = int(os.getenv("DLM_AGENT_DATA_ITEMS", "40"))

READ_PROMPT = """You read requests for a trace data sampling agent. Reply with one JSON object and nothing else:
{"action": "evaluate" | "apply" | "cost" | "help",
 "sampling_rate": number between 0 and 1, or null,
 "window_seconds": integer, or null,
 "service": service name, or null,
 "method": "random" | "error_first" | "errors_and_slow" | "every_endpoint" | "best" | null}

evaluate: compare the sampling methods. apply: run one method (method "best" means the best one).
cost: the request is about money (allocation, cloud, namespace or Kubernetes costs).
help: anything else.
A rate given as a percentage becomes a fraction (30% is 0.3). "head" or "probabilistic"
sampling means random. Tail or error-based sampling means error_first. Latency-based means
errors_and_slow. Only fill a field the request states.

Request: """

METHOD_NAMES = {k: v[0].split(":")[0] for k, v in sampling.METHODS.items()}


# ---- reading the request -------------------------------------------------------------------

def read_by_rules(text: str) -> Dict[str, Any]:
    """The request's intent, read with regular expressions."""
    low = text.lower()
    plan: Dict[str, Any] = {"action": "evaluate", "sampling_rate": None, "window_seconds": None,
                            "service": None, "method": None}
    if re.search(r"\b(cost|costs|allocation|kubecost|spend|spending|billing)\b", low) and "sampl" not in low:
        plan["action"] = "cost"
        return plan
    m = re.search(r"(\d{1,3}(?:\.\d+)?)\s*(%|percent)", low)
    if m:
        plan["sampling_rate"] = float(m.group(1)) / 100
    else:
        m = re.search(r"(?<![\d.])(0?\.\d+|1\.0)(?![\d.])", low)
        if m:
            plan["sampling_rate"] = float(m.group(1))
    m = re.search(r"window\s*(?:of\s*)?(\d+)\s*(s|sec|seconds|m|min|minutes|h|hours?)?", low) or \
        re.search(r"last\s+(\d+)\s*(s|sec|seconds|m|min|minutes|h|hours?)\b", low)
    if m:
        n, unit = int(m.group(1)), (m.group(2) or "s")
        plan["window_seconds"] = n * (3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1)
    m = re.search(r"(?:for|of|in)\s+(?:the\s+)?([a-z][a-z0-9-]+)\s+service\b", low) or \
        re.search(r"\bservice\s+[\"']?([a-z][a-z0-9-]+)", low)
    if m and m.group(1) not in {"each", "every", "all", "the", "a", "one"}:
        plan["service"] = m.group(1)
    if re.search(r"\b(random|head|probabilistic)\b", low):
        plan["method"] = "random"
    elif re.search(r"\b(slow|latency)\b", low):
        plan["method"] = "errors_and_slow"
    elif re.search(r"\b(error|errors|tail)\b", low) and "sampl" in low:
        plan["method"] = "error_first"
    elif re.search(r"\b(endpoint|endpoints)\b", low):
        plan["method"] = "every_endpoint"
    elif re.search(r"\bbest\b", low):
        plan["method"] = "best"
    if re.search(r"\b(apply|execute|run|use|go ahead|proceed)\b", low) and plan["method"]:
        plan["action"] = "apply"
    elif re.search(r"\b(apply|execute)\b", low):
        plan["action"], plan["method"] = "apply", "best"
    if plan["action"] == "evaluate" and not re.search(r"sampl|prun|trace|reduc|keep", low):
        plan["action"] = "help"
    return plan


def clean(plan: Dict[str, Any], fallback: Dict[str, Any]) -> Dict[str, Any]:
    """A model's plan with every field checked; a bad field falls back to the rule reading."""
    out = dict(fallback)
    if plan.get("action") in {"evaluate", "apply", "cost", "help"}:
        out["action"] = plan["action"]
    r = plan.get("sampling_rate")
    if isinstance(r, (int, float)) and not isinstance(r, bool):
        r = r / 100 if 1 < r <= 100 else r
        if 0 < r <= 1:
            out["sampling_rate"] = float(r)
    w = plan.get("window_seconds")
    if isinstance(w, int) and not isinstance(w, bool) and w > 0:
        out["window_seconds"] = w
    s = plan.get("service")
    if isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}", s.strip()):
        out["service"] = s.strip()
    if plan.get("method") in set(sampling.METHODS) | {"best"}:
        out["method"] = plan["method"]
    if out["action"] == "apply" and not out.get("method"):
        out["method"] = "best"
    return out


async def read_request(text: str) -> Dict[str, Any]:
    rules = read_by_rules(text)
    if not os.getenv("RITS_API_KEY"):
        return {**rules, "read_by": "rules"}
    try:
        from .rits import ChatRits
        model = ChatRits(model=MODEL_NAME, temperature=0)
        reply = await asyncio.wait_for(model.ainvoke(READ_PROMPT + text), LLM_TIMEOUT_S)
        m = re.search(r"\{.*\}", str(reply.content), re.S)
        plan = json.loads(m.group(0)) if m else {}
        return {**clean(plan, rules), "read_by": "model"}
    except Exception as e:  # the model is an aid, not a dependency
        logger.warning("Reading the request with the model failed (%s); using the rules", e)
        return {**rules, "read_by": "rules"}


# ---- answering -----------------------------------------------------------------------------

def pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def count(n: int, noun: str) -> str:
    return f"{n:,} {noun}" if n == 1 else f"{n:,} {noun}s"


def _table(rows: List[dict]) -> str:
    head = "| Method | Score | Errors kept | Slowest traces kept | Services kept | Endpoints kept | Data saved |\n" \
           "|---|---|---|---|---|---|---|"
    lines = [f"| {METHOD_NAMES[r['method']]} | {r['score']:.2f} | {r['errors_kept_n']} of {r['errors_total']} | "
             f"{pct(r['slow_kept'])} | {pct(r['services_kept'])} | {pct(r['endpoints_kept'])} | "
             f"{pct(r['data_saved'])} |" for r in rows]
    return "\n".join([head, *lines])


def _scope(plan: Dict[str, Any], facts: Dict[str, Any]) -> str:
    where = f" of the {plan['service']} service" if plan.get("service") else ""
    window = f" from the last {plan['window_seconds']} seconds of data" if plan.get("window_seconds") else ""
    return (f"{count(facts['traces'], 'trace')}{where}{window} ({count(facts['calls'], 'call')}, "
            f"{count(facts['errors'], 'trace')} with an error, {count(facts['services'], 'service')}, "
            f"{count(facts['endpoints'], 'endpoint')})")


def answer_evaluate(traces, plan, facts, rate) -> tuple[str, List[int]]:
    rows = sampling.evaluate(traces, rate)
    best = rows[0]
    rand = next(r for r in rows if r["method"] == "random")
    budget = sampling.budget_for(len(traces), rate)
    lines = [f"I compared {len(rows)} sampling methods on {_scope(plan, facts)}. Each keeps {pct(rate)} of "
             f"the traces ({budget:,} traces).", "", _table(rows), ""]
    lines.append(f"**Recommended: {METHOD_NAMES[best['method']]}.** {best['description'].split(': ', 1)[1].capitalize()}. "
                 f"It scores {best['score']:.2f} and saves {pct(best['data_saved'])} of the stored calls.")
    if best["method"] != "random" and facts["errors"]:
        lines.append(f"It keeps {best['errors_kept_n']} of the {facts['errors']} traces with an error, where random "
                     f"sampling keeps {rand['errors_kept_n']}.")
    if rand["lost_services"] and not best["lost_services"]:
        lines.append(f"Random sampling also loses every trace of {', '.join(rand['lost_services'])}.")
    lines += ["", f"To use it, ask to apply {METHOD_NAMES[best['method']].lower()} sampling at {pct(rate)}."]
    return "\n".join(lines), best["kept"]


def answer_apply(traces, plan, facts, rate) -> tuple[str, List[int]]:
    method = plan.get("method") or "best"
    if method == "best":
        method = sampling.evaluate(traces, rate)[0]["method"]
    kept = sampling.apply(traces, method, rate)
    s = sampling.score(traces, kept)
    lines = [f"Applied **{METHOD_NAMES[method]}** sampling at {pct(rate)} to {_scope(plan, facts)}.", "",
             f"- Keeps {len(kept):,} of {len(traces):,} traces and saves {pct(s['data_saved'])} of the stored calls.",
             f"- Keeps {s['errors_kept_n']} of the {s['errors_total']} traces with an error, "
             f"{pct(s['slow_kept'])} of the slowest traces, {pct(s['services_kept'])} of the services and "
             f"{pct(s['endpoints_kept'])} of the endpoints (score {s['score']:.2f})."]
    if s["lost_services"]:
        lines.append(f"- No trace is kept for {', '.join(s['lost_services'])}.")
    lines += ["", "The demo's trace store is read-only, so nothing is deleted: the kept traces are returned "
                  "below, and these are the traces a live system would keep."]
    return "\n".join(lines), kept


COST_ANSWER = ("This demo has no cost data: Kubernetes namespace and cloud costs are not in its data sources, "
               "so I can't report them. What I can do is cut the cost of storing traces. Ask me, for example, "
               "to compare trace sampling methods at a 30% sampling rate.")

HELP_ANSWER = ("I reduce the volume of stored trace data by sampling, without losing the traces that matter. "
               "I can compare sampling methods (random, errors first, errors and slow first, every endpoint) at "
               "a sampling rate, for all services or one, and apply the one you choose. For example: "
               "\"Compare trace sampling methods at a 30% sampling rate\".")


class TracePruningAgent:
    SUPPORTED_CONTENT_TYPES = ["text", "text/plain"]

    def __init__(self):
        self.last_rate: Dict[str, float] = {}  # per conversation, so "apply the best one" keeps the rate

    async def process_request(self, query: str, context_id: str) -> AsyncGenerator[Dict[str, Any], None]:
        plan = await read_request(query)
        logger.info("ContextID %s: plan %s", context_id, plan)
        yield {"type": "thought", "content": f"Read the request as {plan}"}

        if plan["action"] in ("cost", "help"):
            text = COST_ANSWER if plan["action"] == "cost" else HELP_ANSWER
            yield {"type": "ai_message", "content": text, "parts": [text]}
            return

        rate = plan.get("sampling_rate") or self.last_rate.get(context_id) or sampling.DEFAULT_RATE
        self.last_rate[context_id] = rate
        notes = []
        if re.search(r"\.(json|csv|parquet)\b|\"[^\"]+\"|\bfile\b", query):
            notes.append("This demo samples the traces in its GraphQL API, not files, so I used those.")

        query_text = sampling.traces_query(service=plan.get("service"))
        yield {"type": "tool_call", "content": f"Running GraphQL query:\n{query_text}"}
        try:
            traces = await asyncio.to_thread(sampling.fetch_traces, query_text)
        except sampling.GraphQLError as e:
            text = f"I could not read the traces: {e}."
            yield {"type": "ai_message", "content": text, "parts": [text, "Query used:\n" + query_text]}
            return

        if not traces and plan.get("service"):
            # A service with no traces is usually a misread name: say so, and use every service.
            all_query = sampling.traces_query()
            try:
                traces = await asyncio.to_thread(sampling.fetch_traces, all_query)
            except sampling.GraphQLError as e:
                traces = []
                logger.warning("Fetching all traces failed: %s", e)
            if traces:
                names = sorted({sampling._service(t) for t in traces})
                notes.append(f"There are no traces for a service called {plan['service']}, so I used every "
                             f"service ({', '.join(names)}).")
                plan["service"], query_text = None, all_query

        windowed = sampling.within_window(traces, plan.get("window_seconds"))
        if plan.get("window_seconds") and len(windowed) < 2:
            notes.append(f"Fewer than two traces fall in a {plan['window_seconds']}-second window, so I used all of them.")
            plan["window_seconds"] = None
        else:
            traces = windowed
        if len(traces) < 2:
            who = f" for the service {plan['service']}" if plan.get("service") else ""
            text = f"There are not enough traces{who} to sample ({len(traces)} found)."
            yield {"type": "ai_message", "content": text, "parts": [text, "Query used:\n" + query_text]}
            return

        facts = sampling.describe(traces)
        answer = answer_apply if plan["action"] == "apply" else answer_evaluate
        text, kept = answer(traces, plan, facts, rate)
        if notes:
            text = " ".join(notes) + "\n\n" + text
        data = {"data": {"itbench_traces": sampling.sample_view(traces, kept, DATA_ITEMS)}}
        yield {"type": "ai_message", "content": text,
               "parts": [text, "Query used:\n" + query_text, json.dumps(data)]}

    def get_capabilities_description(self) -> List[str]:
        return [
            "Compares trace sampling methods on the traces in the GraphQL API and recommends one.",
            "Applies a chosen sampling method and reports what the kept sample still shows.",
        ]

    async def cleanup(self):
        return None

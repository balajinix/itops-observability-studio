"""A2A executor for the chart agent.

Runs the pipeline in src/chart_agent.py and returns each rendered chart as a PNG file part
with its Vega-Lite specification, plus a short text summary. The task always ends in a
final state (completed, or failed with a reason). It never asks for more input, because a
request that stops at input_required closes the event queue of a non-streaming call, which
the orchestrator then sees as "Queue is closed".
"""

import base64
import json
import logging
import os
import re
import uuid

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import FilePart, FileWithBytes, Part, TaskState, TextPart, UnsupportedOperationError
from a2a.utils.errors import ServerError

from src import chart_agent

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FALLBACK_FILES = {  # the original Instana metrics files, used only when present
    "endpoint": "data/instana_endpoint_metrics.csv",
    "service": "data/instana_service_metrics.csv",
    "application": "data/instana_application_metrics.csv",
}


def fallback_csv(request: str):
    text = request.lower()
    for word, rel in FALLBACK_FILES.items():
        path = os.path.join(AGENT_DIR, rel)
        if word in text and os.path.exists(path):
            return path
    return None


def summary(result: dict) -> str:
    charts = result["charts"]
    done = [c for c in charts if c.get("rendered")]
    lines = [f"Drew {len(done)} of {len(charts)} proposed charts from {result.get('rows', 0)} rows "
             f"(data from {result['source']})."]
    for c in charts:
        state = "rendered" if c.get("rendered") else f"failed: {c.get('last_error', 'unknown')}"
        extra = []
        if c.get("repairs"):
            extra.append(f"{c['repairs']} repair(s)")
        if c.get("critique"):
            extra.append(f"review: {c['critique'].get('verdict')}")
        if c.get("revised"):
            extra.append("revised after review")
        lines.append(f"- {c['title']} ({state}{'; ' + ', '.join(extra) if extra else ''}). {c.get('reason', '')}")
    if result.get("query"):
        lines.append(f"Query used:\n{result['query']}")
    return "\n".join(lines)


class DashboardVisualizationAgentExecutor(AgentExecutor):
    """Chart agent executor for the A2A protocol."""

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        if not context.current_task:
            await updater.submit()
        await updater.start_work()
        request = context.get_user_input()
        try:
            result = await chart_agent.make_charts(request, fallback_csv(request))
        except Exception as e:  # noqa: BLE001 - report every failure as a failed task
            logger.exception("chart pipeline failed")
            await updater.update_status(TaskState.failed, final=True, message=updater.new_agent_message(
                [Part(root=TextPart(text=f"The chart agent failed: {e}"))]))
            return
        logger.info("chart calls so far: %s", dict(chart_agent.CALLS))
        if result.get("error"):
            await updater.add_artifact([Part(root=TextPart(text=f"No chart drawn: {result['error']} "
                                                                 f"(data source: {result['source']})."))],
                                       name="visualization_result")
            await updater.complete()
            return
        await updater.add_artifact([Part(root=TextPart(text=summary(result)))], name="visualization_result")
        for i, c in enumerate(result["charts"]):
            if not c.get("rendered"):
                continue
            slug = re.sub(r"[^a-z0-9]+", "_", c["title"].lower()).strip("_")[:48] or "chart"
            name = f"{slug}_{uuid.uuid4().hex[:6]}.png"
            await updater.add_artifact([
                Part(root=FilePart(file=FileWithBytes(bytes=base64.b64encode(c["png"]).decode(),
                                                      mimeType="image/png", name=name))),
                Part(root=TextPart(text=json.dumps({"title": c["title"], "vegalite_spec": c["spec"]}))),
            ], name=name)
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise ServerError(error=UnsupportedOperationError())

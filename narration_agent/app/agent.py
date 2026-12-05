"""The narration agent: turns an answer into a short spoken data story and reads it aloud.

Input: the answer as text.
Steps: summarise it into a short story (story.py), rewrite the story for the ear
(speakable.py), then speak it (voice.py).
Output, as one A2A artifact with three parts:
  text   the words the narrator speaks
  file   the audio, audio/wav, 24 kHz mono
  data   the story and where it came from, each sentence with its start and end time in the
         audio, timings, and the number checks
"""
from __future__ import annotations

import asyncio
import base64
import logging
from typing import Optional

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import (DataPart, FilePart, FileWithBytes, InvalidParamsError, Part, TaskState,
                       TextPart)
from a2a.utils import new_agent_text_message, new_task
from a2a.utils.errors import ServerError

from app.speakable import check, sentences, speakable
from app.story import explain, summarize
from app.voice import Engine, KokoroEngine, narrate

logger = logging.getLogger(__name__)
MAX_STORY_CHARS = 12000  # the longest answer that is summarised


def prepare(answer: str, summarizer=summarize) -> dict:
    """The story, the script, its sentences and the number checks, before any audio is made."""
    return script_for(summarizer(answer))


def script_for(story: dict) -> dict:
    script = speakable(story["story"])
    return {"story": story, "script": script, "sentences": sentences(script),
            "check": check(story["story"], script)}


class NarrationAgentExecutor(AgentExecutor):
    def __init__(self, engine: Optional[Engine] = None, summarizer=summarize, explainer=explain):
        self._engine = engine
        self.summarizer = summarizer
        self.explainer = explainer

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            self._engine = KokoroEngine()
        return self._engine

    def warm_up(self) -> None:
        """Load the model and speak one word, so the first real request is not slow."""
        narrate(self.engine, ["Ready."])

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        story = (context.get_user_input() or "").strip()
        if not story:
            raise ServerError(error=InvalidParamsError(message="There is no story to read aloud."))
        task = context.current_task or new_task(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.contextId)

        view = next((p.root.data for p in (context.message.parts if context.message else [])
                     if getattr(p.root, "kind", "") == "data" and (p.root.data or {}).get("mode") == "explain"), None)
        if view:  # explain the chart or data graph on screen
            plan = await asyncio.to_thread(lambda: script_for(self.explainer(
                view.get("kind", "graph"), view.get("title", ""), view.get("facts", ""), view.get("image_b64"))))
        else:     # summarise an answer
            plan = await asyncio.to_thread(prepare, story[:MAX_STORY_CHARS], self.summarizer)
        if not plan["sentences"]:
            await updater.update_status(TaskState.failed, new_agent_text_message(
                "The story has no prose to read aloud (only tables or code).", task.contextId, task.id),
                final=True)
            return
        await updater.update_status(TaskState.working, new_agent_text_message(
            f"Reading a {len(plan['sentences'])}-sentence summary aloud.", task.contextId, task.id))
        try:
            spoken = await asyncio.to_thread(narrate, self.engine, plan["sentences"])
        except Exception as e:  # the engine failed: say so rather than return silence
            logger.exception("narration failed")
            await updater.update_status(TaskState.failed, new_agent_text_message(
                f"Could not make the audio: {e}", task.contextId, task.id), final=True)
            return

        info = {"story": plan["story"]["story"], "story_source": plan["story"]["source"],
                "story_check": plan["story"]["check"],
                "sentences": spoken["sentences"], "timing": spoken["timing"], "check": plan["check"],
                "engine": self.engine.name, "voice": self.engine.voice,
                "truncated": len(story) > MAX_STORY_CHARS}
        logger.info("narrated %s sentences: %s", len(plan["sentences"]), spoken["timing"])
        await updater.add_artifact([
            Part(root=TextPart(text=plan["script"])),
            Part(root=FilePart(file=FileWithBytes(
                bytes=base64.b64encode(spoken["wav"]).decode(), mimeType="audio/wav", name="story.wav"))),
            Part(root=DataPart(data=info)),
        ], name="narration")
        await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise ServerError(error=InvalidParamsError(message="A narration cannot be cancelled."))

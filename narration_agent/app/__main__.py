import logging
import os
import sys

import click
import uvicorn
from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentSkill
from dotenv import load_dotenv

from app.agent import NarrationAgentExecutor

load_dotenv()
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), stream=sys.stdout,
                    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

AGENT_NAME = "Narration Agent"
AGENT_VERSION = "0.1.0"
AGENT_DESCRIPTION = (
    "Reads a data story aloud. It rewrites the story for listening (ids, units, abbreviations), "
    "checks that every number is kept, and returns the audio with the time of each sentence. "
    "The voice runs locally (Kokoro-82M), so the story never leaves the machine."
)


@click.command()
@click.option("--host", default=os.getenv("AGENT_HOST", "localhost"))
@click.option("--port", default=int(os.getenv("AGENT_PORT", 8005)))
def main(host: str, port: int):
    card = AgentCard(
        name=AGENT_NAME, description=AGENT_DESCRIPTION, url=f"http://{host}:{port}/",
        version=AGENT_VERSION, defaultInputModes=["text/plain"],
        defaultOutputModes=["text/plain", "audio/wav", "application/json"],
        capabilities=AgentCapabilities(streaming=False),
        skills=[AgentSkill(
            id="narrate_story", name="Read a data story aloud",
            description="Turns a written data story into speech, with the spoken text and sentence timings.",
            tags=["audio", "speech", "voice", "narration", "data story"],
            examples=["Errors and slow first kept all 24 traces with errors and saved 66% of the data."],
        )],
    )
    executor = NarrationAgentExecutor()
    logger.info("Loading the voice...")
    executor.warm_up()
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore())
    app = A2AStarletteApplication(agent_card=card, http_handler=handler).build()
    logger.info("%s v%s on http://%s:%s", AGENT_NAME, AGENT_VERSION, host, port)
    uvicorn.run(app, host=host, port=port, log_config=None)


if __name__ == "__main__":
    main()

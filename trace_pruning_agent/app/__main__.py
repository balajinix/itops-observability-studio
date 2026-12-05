import logging
import os
import sys
import click
import httpx
import uvicorn
import asyncio # For cleanup

from a2a.server.apps import A2AStarletteApplication
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.tasks import InMemoryPushNotifier, InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentSkill,
)

from agent_analytics.instrumentation import agent_analytics_sdk
agent_analytics_sdk.initialize_logging(
    logs_dir_path="./logs/analytics",
    log_filename="trace_pruning_agent_server"
)

from app.agent import TracePruningAgent
from app.agent_executor import TracePruningAgentExecutor
from dotenv import load_dotenv

load_dotenv()


LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


AGENT_NAME = "Trace Pruning Agent"
AGENT_DESCRIPTION = (
    "Reduces stored trace data by sampling, without losing the traces that matter. It reads the "
    "traces through the GraphQL API, compares sampling methods at a given rate (random, errors "
    "first, errors and slow first, every endpoint), recommends the best and applies one."
)
AGENT_VERSION = "2.0.0"

agent_skills = [
    AgentSkill(
        id="evaluate_sampling_methods",
        name="Compare trace sampling methods",
        description="Compares sampling methods on the traces at a sampling rate, scoring what each keeps "
                    "(traces with errors, slow traces, services, endpoints) and the data it saves.",
        tags=["trace", "sampling", "pruning", "telemetry", "data reduction", "evaluate", "compare"],
        examples=[
            "Compare trace sampling methods at a 30% sampling rate.",
            "Evaluate all the sampling methods for the checkout service at rate 0.2.",
        ],
    ),
    AgentSkill(
        id="apply_sampling_method",
        name="Apply a trace sampling method",
        description="Applies one sampling method (or the best one) and reports what the kept sample shows.",
        tags=["trace", "sampling", "pruning", "apply", "reduce data"],
        examples=[
            "Apply the best sampling method at 30%.",
            "Apply errors first sampling at 0.1.",
        ],
    ),
]

@click.command()
@click.option('--host', 'host', default=os.getenv('AGENT_HOST', 'localhost'))
@click.option('--port', 'port', default=int(os.getenv('AGENT_PORT', 8004)))  # Changed port
def main(host: str, port: int):
    """Starts the DLM Agent server using A2A protocol."""
    logger.info(f"Starting {AGENT_NAME} server v{AGENT_VERSION} on http://{host}:{port}")

    agent_capabilities = AgentCapabilities(
        streaming=True,  # Set to True because process_request is an async generator
        pushNotifications=True, # Standard to enable
        stateTransitionHistory=True # Useful to see task history
    )

    agent_card = AgentCard(
        name=AGENT_NAME,
        description=AGENT_DESCRIPTION,
        url=f'http://{host}:{port}/',
        version=AGENT_VERSION,
        defaultInputModes=TracePruningAgent.SUPPORTED_CONTENT_TYPES,
        defaultOutputModes=TracePruningAgent.SUPPORTED_CONTENT_TYPES,
        capabilities=agent_capabilities,
        skills=agent_skills,
    )

    agent_executor = TracePruningAgentExecutor()

    httpx_client = httpx.AsyncClient()
    
    request_handler = DefaultRequestHandler(
        agent_executor=agent_executor,
        task_store=InMemoryTaskStore(), 
        push_notifier=InMemoryPushNotifier(httpx_client), 
    )
    
    server = A2AStarletteApplication(
        agent_card=agent_card, http_handler=request_handler
    )

    async def on_shutdown():
        logger.info("Server is shutting down. Cleaning up agent resources...")
        await agent_executor.cleanup() 
        await httpx_client.aclose()   
        logger.info("Agent resources cleaned up.")

    app = server.build()
    app.add_event_handler("shutdown", on_shutdown)

    logger.info(f"Agent Card: {agent_card.model_dump_json(indent=2, exclude_none=True)}")
    logger.info(f"{AGENT_NAME} ready to serve requests!")
    logger.info("Available capabilities via MCP and Langchain:")
    
    # Create agent instance to get capabilities
    agent_instance = TracePruningAgent()
    if hasattr(agent_instance, 'get_capabilities_description'):
        for cap_desc in agent_instance.get_capabilities_description(): 
            logger.info(f"{cap_desc}")
    else:
        logger.info("Kubecost integration for cost monitoring")
        logger.info("Trace sampling and evaluation")
        logger.info("MCP protocol support")

    uvicorn.run(app, host=host, port=port, log_config=None) 

if __name__ == "__main__":
    main()

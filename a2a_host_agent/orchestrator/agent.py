import asyncio
import base64
import json
import uuid
import os
from datetime import datetime
from typing import Any, AsyncIterable, List, Dict

import httpx
import nest_asyncio
from a2a.client import A2ACardResolver
from a2a.types import (
    AgentCard,
    MessageSendParams,
    SendMessageRequest,
    SendMessageResponse,
    SendMessageSuccessResponse,
    Task,
)
from dotenv import load_dotenv
from google.adk import Agent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.artifacts import InMemoryArtifactService
from google.adk.memory.in_memory_memory_service import InMemoryMemoryService
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from agent_analytics.instrumentation import agent_analytics_sdk
agent_analytics_sdk.initialize_logging(
    logs_dir_path="./logs/analytics",
    log_filename="solis_dal_orchestrator"
)

from .remote_agent_connection import RemoteAgentConnections
from .solis_dal_tools import (
    coordinate_data_access,
    get_access_status,
    generate_dal_report,
)

load_dotenv()
nest_asyncio.apply()


def orchestrator_model():
    """The orchestrator's model: Gemini through Google's API by default, or through a
    LiteLLM gateway when LITELLM_BASE is set. ORCHESTRATOR_MODEL names the model, for
    example gcp/gemini-3.6-flash on the gateway. The gateway key is read from the file
    named by LITELLM_KEY_FILE, so it never sits in an environment file or a log."""
    name = os.getenv("ORCHESTRATOR_MODEL", "gemini-2.5-flash")
    base = os.getenv("LITELLM_BASE")
    if not base:
        return name
    from google.adk.models.lite_llm import LiteLlm

    with open(os.path.expanduser(os.environ["LITELLM_KEY_FILE"])) as f:
        key = f.read().strip()
    print(f"Orchestrator model: {name} through the LiteLLM gateway")
    return LiteLlm(model=f"openai/{name}", api_base=base.rstrip("/") + "/v1", api_key=key)


def get_agent_urls() -> List[str]:
    """Get agent URLs from environment variables or use defaults."""
    # Check for environment variable with comma-separated URLs
    env_urls = os.getenv("AGENT_URLS")
    if env_urls:
        return [url.strip() for url in env_urls.split(",") if url.strip()]
    
    # Default URLs - try common ports
    default_urls = [
        "http://localhost:8001",  # GraphQL Query Agent
        "http://localhost:8002",  # Schema Mapping Agent
        "http://localhost:8003",  # Data Dashboard Agent  
        "http://localhost:8004",  # Trace Pruning Agent
    ]
    
    return default_urls


class SolisDALOrchestrator:
    def __init__(self):
        self.remote_agent_connections: Dict[str, RemoteAgentConnections] = {}
        self.cards: Dict[str, AgentCard] = {}
        self.agents: str = ""
        self._agent = self.create_agent()
        self._user_id = "solis_dal_orchestrator"
        self._runner = Runner(
            app_name=self._agent.name,
            agent=self._agent,
            artifact_service=InMemoryArtifactService(),
            session_service=InMemorySessionService(),
            memory_service=InMemoryMemoryService(),
        )

    async def _async_init_components(self, remote_agent_addresses: List[str]):
        """Initialize connections to available agents."""
        successful_connections = 0
        
        async with httpx.AsyncClient(timeout=10) as client:  # Shorter timeout
            for address in remote_agent_addresses:
                card_resolver = A2ACardResolver(client, address)
                try:
                    print(f"Attempting to connect to agent at {address}...")
                    card = await card_resolver.get_agent_card()
                    card = card.model_copy(update={"memory": {"type": "ephemeral"}})
                    remote_connection = RemoteAgentConnections(
                        agent_card=card, agent_url=address
                    )
                    self.remote_agent_connections[card.name] = remote_connection
                    self.cards[card.name] = card
                    successful_connections += 1
                    print(f"Successfully connected to {card.name} at {address}")
                    
                except httpx.ConnectError as e:
                    print(f"Failed to connect to {address}: Connection refused")
                except httpx.TimeoutException:
                    print(f"Failed to connect to {address}: Timeout")
                except Exception as e:
                    print(f"Error initializing {address}: {e}")

        if successful_connections == 0:
            print("Warning: No agents are currently available")
            self.agents = "No agents currently available. Please start agents and restart orchestrator."
        else:
            print(f"Successfully connected to {successful_connections} agent(s)")
            agent_info = [
                json.dumps({
                    "name": card.name, 
                    "description": card.description,
                })
                for card in self.cards.values()
            ]
            self.agents = "\n".join(agent_info)

    @classmethod
    async def create(cls, remote_agent_addresses: List[str] = None):
        """Create orchestrator instance with flexible agent discovery."""
        if remote_agent_addresses is None:
            remote_agent_addresses = get_agent_urls()
            
        instance = cls()
        await instance._async_init_components(remote_agent_addresses)
        return instance

    def determine_best_agent(self, user_message: str) -> str:
        """
        Enhanced smart routing logic to determine the best agent for a user message.
        Returns the agent name that should handle the request.
        """
        user_message_lower = user_message.lower()
        
        # Define keyword patterns for each agent with more specific matching
        
        # Trace Pruning Agent keywords (highest priority for cost/trace queries)
        trace_pruning_keywords = [
            'namespace allocation costs', 'allocation costs', 'namespace costs', 
            'cost alerts', 'cloud costs', 'kubecost', 'kubernetes costs',
            'trace sampling', 'sampling methods', 'sampling method', 'sampling rate', 'trace data',
            'trace optimization', 'reduce trace data', 'trace pruning', 'prune traces', 'trace volume',
            'cost optimization',
            'namespace allocation', 'cpu costs', 'ram costs', 'memory costs',
            'cost reduction', 'data reduction', 'telemetry costs'
        ]
        
        # Dashboard Agent keywords (visualization focus)
        dashboard_keywords = [
            'dashboard', 'visualize', 'visualization', 'chart', 'charts', 'graph', 'graphs',
            'plot', 'plotting', 'create visualization', 'generate charts',
            'performance metrics', 'trends', 'overview', 'comprehensive dashboard',
            'interactive charts', 'data visualization', 'visual', 'analytics',
            'show me data', 'display data', 'create charts', 'generate dashboard',
            'endpoint visualizations', 'application performance', 'service metrics',
            'endpoint metrics', 'performance trends', 'metrics overview'
        ]
        
        graphql_keywords = [
            'graphql', 'query', 'generate query', 'fetch data', 'database query',
            'instana_applications', 'graphql query', 'data query', 'sql query',
            'query generation', 'database', 'fetch', 'retrieve data'
        ]
        
        schema_keywords = [
            'map', 'mapping', 'transform', 'schema mapping', 'convert schema',
            'turbo', 'concert', 'vulnerabilities to', 'schema transformation',
            'data mapping', 'convert', 'transform data'
        ]
        
        # Score each agent based on keyword matches
        scores = {}
        
        # Trace Pruning Agent scoring (highest priority for cost-related queries)
        trace_score = 0
        for keyword in trace_pruning_keywords:
            if keyword in user_message_lower:
                trace_score += 5  # High weight for exact matches
        
        # Special handling for "allocation costs" - should always go to trace pruning
        if any(phrase in user_message_lower for phrase in ['allocation costs', 'namespace costs', 'cost alerts']):
            trace_score += 10
        
        if trace_score > 0:
            scores['Trace Pruning Agent'] = trace_score
        
        # Dashboard Agent scoring (only if not a cost query)
        if trace_score == 0:  # Only consider dashboard if not a cost query
            dashboard_score = 0
            for keyword in dashboard_keywords:
                if keyword in user_message_lower:
                    dashboard_score += 3
            
            # Check for visualization indicators
            viz_indicators = ['show me', 'display', 'visualize', 'chart', 'dashboard']
            for indicator in viz_indicators:
                if indicator in user_message_lower:
                    dashboard_score += 2
            
            if dashboard_score > 0:
                scores['Dashboard_Visualization_Agent'] = dashboard_score
        
        # GraphQL Agent scoring
        graphql_score = sum(2 if keyword in user_message_lower else 0 for keyword in graphql_keywords)
        if graphql_score > 0:
            scores['GraphQL Query Agent'] = graphql_score
        
        # Schema Mapping Agent scoring
        schema_score = sum(2 if keyword in user_message_lower else 0 for keyword in schema_keywords)
        if schema_score > 0:
            scores['GraphQL_Schema_Mapping_Agent'] = schema_score
        
        # Return the agent with the highest score
        if scores:
            best_agent = max(scores, key=scores.get)
            print(f"🎯 Enhanced routing: '{user_message[:50]}...' -> {best_agent} (score: {scores[best_agent]})")
            return best_agent
        
        # Fallback: if no clear match, check for general data terms
        data_terms = ['data', 'metrics', 'performance', 'analysis', 'report']
        if any(term in user_message_lower for term in data_terms):
            # If it contains cost-related terms, go to trace pruning
            if any(cost_term in user_message_lower for cost_term in ['cost', 'allocation', 'namespace']):
                print(f"🎯 Fallback to Trace Pruning for cost-related query: '{user_message[:50]}...'")
                return 'Trace Pruning Agent'
            else:
                print(f"🎯 Fallback to Dashboard for general data query: '{user_message[:50]}...'")
                return 'Dashboard_Visualization_Agent'
        
        # No clear match - let the LLM decide
        print(f"🤔 No clear routing match for: '{user_message[:50]}...', using LLM routing")
        return None

    def create_agent(self) -> Agent:
        return Agent(
            model=orchestrator_model(),
            name="Solis_DAL_Orchestrator",
            instruction=self.root_instruction,
            description="Orchestrates data access layer operations across specialized agents.",
            tools=[
                self.send_message,
                coordinate_data_access,
                get_access_status,
                generate_dal_report,
            ],
        )

    def root_instruction(self, context: ReadonlyContext) -> str:
        available_agents_text = self.agents if self.agents else "No agents currently available"
 
        return f"""
        Role: You are the Solis DAL Orchestrator, coordinating data access layer operations across specialized agents.

        Available Agent Types:
        - GraphQL Query Agent: Generates and executes GraphQL queries from natural language
        - GraphQL_Schema_Mapping_Agent: Maps and transforms data schemas
        - Dashboard_Visualization_Agent: Creates visualizations and dashboards from data
        - Trace Pruning Agent: Reduces stored trace data by sampling, comparing sampling methods on the traces

        IMPORTANT AGENT CAPABILITIES:

        Dashboard_Visualization_Agent:
        - Draws charts from live data: it asks the GraphQL Query Agent for the data itself, so pass the
          user's chart request as it is, in the user's words
        - If the data is already in the conversation, include those rows unchanged as CSV or JSON in the task
          instead; never invent, summarise or round rows yourself
        - Returns rendered charts, which the user sees as images, plus a short text summary of each chart

        Trace Pruning Agent (the data lifecycle agent):
        - Reads the traces through the GraphQL API itself
        - Compares trace sampling methods at a sampling rate (random, errors first, errors and slow
          first, every endpoint), recommends the best, and applies one on request
        - Has no cost data: it answers cost questions by saying so

        ROUTING RULES:
        - For trace sampling, pruning or reducing trace data, and for cost questions: Use Trace Pruning Agent
        - For visualization, dashboard, chart, or "show me" requests: Use Dashboard_Visualization_Agent
        - For questions that ask for data about applications, vulnerabilities, CVEs, security
          findings, resource or market actions, entities, monitoring metrics or budgets, and for
          GraphQL query generation: Use GraphQL Query Agent. It fetches the data itself.
        - For schema mapping/transformation: Use GraphQL_Schema_Mapping_Agent

        CRITICAL ROUTING INSTRUCTIONS:
        - Trace Pruning Agent handles:
          * "Compare trace sampling methods at a 30% sampling rate"
          * "Apply the best sampling method"
          * "Reduce the trace data without losing errors"
          * "What are my cloud costs?" (it explains there is no cost data)

        - Dashboard_Visualization_Agent handles:
          * "Create endpoint visualizations"
          * "Show application performance metrics"
          * "Generate service health dashboard"
          * "Visualize performance trends"
          * "Create comprehensive dashboard"

        - GraphQL Query Agent handles:
          * "Which applications have the most critical vulnerabilities?"
          * "Show me all Turbonomic market actions"
          * "List the Instana applications"
          * "What resource actions are pending for these applications?"

        - GraphQL_Schema_Mapping_Agent handles:
          * "Map concert vulnerabilities to turbo entities"
          * "Transform schemas between systems"
          * "Schema mapping requests"

        - Do NOT ask for additional data when routing to agents
        - Pass user requests directly to the appropriate agent

        Core Directives:
        - Analyze requests and delegate tasks to appropriate agents
        - Use send_message tool to communicate with available agents
        - Coordinate multi-agent workflows for complex operations
        - If no agents are available, inform the user and suggest starting agents
        - Always check which agents are actually available before routing

        Today's Date: {datetime.now().strftime("%Y-%m-%d")}

        <Currently Available Agents>
        {available_agents_text}
        </Currently Available Agents>

        REMEMBER: 
        - Trace Pruning Agent handles trace sampling and data reduction
        - Dashboard_Visualization_Agent handles visualization and chart requests
        - Both agents have their own data access capabilities
        """

    async def stream(self, query: str, session_id: str) -> AsyncIterable[Dict[str, Any]]:
        """Enhanced stream with smart routing preprocessing."""

        # Check if we should route directly to a specific agent
        best_agent = self.determine_best_agent(query)

        if best_agent and best_agent in self.remote_agent_connections:
            print(f"🚀 Direct routing to {best_agent} for: {query[:50]}...")

            # Create a direct message to the best agent
            try:
                # Create a temporary tool context for direct routing
                class MockToolContext:
                    def __init__(self):
                        self.state = {
                            "task_id": str(uuid.uuid4()),
                            "context_id": str(uuid.uuid4())
                        }

                mock_context = MockToolContext()
                result = await self.send_message(best_agent, query, mock_context)

                yield {
                    "is_task_complete": True,
                    "content": result,
                }
                return

            except Exception as e:
                print(f"Direct routing failed: {e}, falling back to LLM routing")
                # Fall through to normal LLM routing

        # Normal LLM-based routing
        session = await self._runner.session_service.get_session(
            app_name=self._agent.name,
            user_id=self._user_id,
            session_id=session_id,
        )
        content = types.Content(role="user", parts=[types.Part.from_text(text=query)])

        if session is None:
            session = await self._runner.session_service.create_session(
                app_name=self._agent.name,
                user_id=self._user_id,
                state={},
                session_id=session_id,
            )

        async for event in self._runner.run_async(
            user_id=self._user_id, session_id=session.id, new_message=content
        ):
            if event.is_final_response():
                response = ""
                if (
                    event.content
                    and event.content.parts
                    and event.content.parts[0].text
                ):
                    response = "\n".join(
                        [p.text for p in event.content.parts if p.text]
                    )
                
                yield {
                    "is_task_complete": True,
                    "content": response,
                }
            else:
                yield {
                    "is_task_complete": False,
                    "updates": "Orchestrator is coordinating agents...",
                }

    async def send_message(self, agent_name: str, task: str, tool_context: ToolContext):
        """Send message to specified agent with A2A-compatible artifact handling."""
        if not self.remote_agent_connections:
            error_msg = "No agents are currently available. Please start some agents and restart the orchestrator."
            return error_msg

        if agent_name not in self.remote_agent_connections:
            available_agents = list(self.remote_agent_connections.keys())
            error_msg = f"Agent '{agent_name}' not found. Available agents: {available_agents}. Please use exact agent names."
            return error_msg

        client = self.remote_agent_connections[agent_name]
        if not client:
            error_msg = f"Client not available for {agent_name}"
            return error_msg

        state = tool_context.state
        task_id = state.get("task_id", str(uuid.uuid4()))
        context_id = state.get("context_id", str(uuid.uuid4()))
        message_id = str(uuid.uuid4())

        task_request = self._create_structured_task(agent_name, task, task_id)

        payload = {
            "message": {
                "role": "user",
                "parts": [{"type": "text", "text": task_request}],
                "messageId": message_id,
                "taskId": task_id,
                "contextId": context_id,
            },
        }

        message_request = SendMessageRequest(
            id=message_id, params=MessageSendParams.model_validate(payload)
        )

        try:
            print(f"Sending message to {agent_name}...")
            
            send_response: SendMessageResponse = await client.send_message(message_request)
            print(f"send_response from {agent_name}:", send_response)

            if not isinstance(send_response.root, SendMessageSuccessResponse) or not isinstance(
                send_response.root.result, Task
            ):
                print(f"Received a non-success or non-task response from {agent_name}. Cannot proceed.")
                return f"Error: Non-success response from {agent_name}"

            response_content = send_response.root.model_dump_json(exclude_none=True)
            json_content = json.loads(response_content)

            print(f"=== PROCESSING RESPONSE FROM {agent_name} ===")
            print(f"JSON content keys: {json_content.keys()}")

            # Simple artifact extraction (following A2A sample pattern)
            resp = []
            if json_content.get("result", {}).get("artifacts"):
                artifacts = json_content["result"]["artifacts"]
                print(f"Found {len(artifacts)} artifacts")
                
                for artifact in artifacts:
                    if artifact.get("parts"):
                        resp.extend(artifact["parts"])
                        print(f"Added {len(artifact['parts'])} parts to response")

            # If we got parts, return them joined as text
            if resp:
                print(f"=== RETURNING {len(resp)} PARTS FROM {agent_name} ===")
                # Convert parts to text if they're objects
                text_parts = []
                for part in resp:
                    if isinstance(part, dict) and part.get("kind") == "file":
                        # A chart image: save it as an ADK artifact so the chat UI shows it,
                        # and pass only its name to the model, never the image bytes.
                        f = part.get("file") or {}
                        name = f.get("name") or f"{agent_name}_file"
                        try:
                            await tool_context.save_artifact(name, types.Part.from_bytes(
                                data=base64.b64decode(f.get("bytes", "")),
                                mime_type=f.get("mimeType") or "application/octet-stream"))
                            text_parts.append(f"[{name} is shown to the user as an image]")
                        except Exception as e:  # noqa: BLE001 - the text summary still goes back
                            text_parts.append(f"[{name} could not be shown: {e}]")
                        continue
                    if isinstance(part, dict):
                        # Handle different part types
                        if part.get("type") == "text" and part.get("text"):
                            text_parts.append(part["text"])
                        elif part.get("content"):
                            text_parts.append(str(part["content"]))
                        else:
                            text_parts.append(str(part))
                    elif isinstance(part, str):
                        text_parts.append(part)
                    else:
                        text_parts.append(str(part))
                
                return "\n".join(text_parts) if text_parts else "No readable content in artifacts"
            
            # Fallback: check for direct content in result
            result = json_content.get("result", {})
            if result.get("content"):
                print(f"No artifacts, but found direct content from {agent_name}")
                return result["content"]
            
            print(f"No artifacts or content found from {agent_name}")
            return f"Task completed by {agent_name} (no content returned)"

        except Exception as e:
            error_msg = f"Error communicating with {agent_name}: {str(e)}"
            print(error_msg)
            return error_msg

    async def send_message2(self, agent_name: str, task: str, tool_context: ToolContext):
        """Send message to specified agent with better error handling."""
        if not self.remote_agent_connections:
            error_msg = "No agents are currently available. Please start some agents and restart the orchestrator."
            return error_msg

        if agent_name not in self.remote_agent_connections:
            available_agents = list(self.remote_agent_connections.keys())
            error_msg = f"Agent '{agent_name}' not found. Available agents: {available_agents}. Please use exact agent names."
            return error_msg

        client = self.remote_agent_connections[agent_name]
        if not client:
            error_msg = f"Client not available for {agent_name}"
            return error_msg

        state = tool_context.state
        task_id = state.get("task_id", str(uuid.uuid4()))
        context_id = state.get("context_id", str(uuid.uuid4()))
        message_id = str(uuid.uuid4())

        task_request = self._create_structured_task(agent_name, task, task_id)

        payload = {
            "message": {
                "role": "user",
                "parts": [{"type": "text", "text": task_request}],
                "messageId": message_id,
                "taskId": task_id,
                "contextId": context_id,
            },
        }

        message_request = SendMessageRequest(
            id=message_id, params=MessageSendParams.model_validate(payload)
        )

        try:
            print(f"Sending message to {agent_name}...")
            
            send_response: SendMessageResponse = await client.send_message(message_request)

            if not isinstance(send_response.root, SendMessageSuccessResponse) or not isinstance(
                send_response.root.result, Task
            ):
                error_msg = f"Error: Non-success response from {agent_name}"
                return error_msg

            response_content = send_response.root.model_dump_json(exclude_none=True)
            json_content = json.loads(response_content)

            print(f"=== PROCESSING RESPONSE FROM {agent_name} ===")

            artifacts_found = []
            if json_content.get("result", {}).get("artifacts"):
                artifacts = json_content["result"]["artifacts"]
                print(f"Found {len(artifacts)} artifacts")

                for i, artifact in enumerate(artifacts):
                    print(f"Processing artifact {i}: {type(artifact)}")

                    # Handle different artifact structures
                    if isinstance(artifact, dict):
                        content = None

                        if artifact.get("parts"):
                            parts = artifact["parts"]
                            if isinstance(parts, list) and len(parts) > 0:
                                content = str(parts[0])
                        elif artifact.get("content"):
                            content = artifact["content"]
                        elif artifact.get("text"):
                            content = artifact["text"]
                        elif artifact.get("data"):
                            content = str(artifact["data"])

                        # Apply size limits to prevent token overflow
                        if content:
                            if len(content) > 50000:  # 50KB limit
                                print(f"  Large artifact detected ({len(content)} chars), truncating...")
                                content = content[:10000] + "\n... (Large response truncated to prevent token limit)"
                            artifacts_found.append(content)

                    elif isinstance(artifact, str):
                        # Direct string artifact - also apply size limits
                        if len(artifact) > 50000:
                            print(f"  Large string artifact detected ({len(artifact)} chars), truncating...")
                            artifact = artifact[:10000] + "\n... (Large response truncated)"
                        artifacts_found.append(artifact)
                    else:
                        # Unknown artifact type
                        print(f"  Unknown artifact type: {type(artifact)}")
                        artifacts_found.append(str(artifact))

            # Also check for direct content in result
            result = json_content.get("result", {})
            if result.get("content") and not artifacts_found:
                print("No artifacts found, checking result.content")
                content = result["content"]
                if len(content) > 50000:
                    content = content[:10000] + "\n... (Large response truncated)"
                artifacts_found.append(content)

            # Format the response
            if artifacts_found:
                print(f"=== RETURNING {len(artifacts_found)} ARTIFACTS ===")
                # Join multiple artifacts with separators
                if len(artifacts_found) == 1:
                    return artifacts_found[0]
                else:
                    response_parts = []
                    for i, artifact in enumerate(artifacts_found):
                        response_parts.append(f"=== Artifact {i+1} ===\n{artifact}")
                    return "\n\n".join(response_parts)
            else:
                print("No artifacts found, returning completion message")
                return f"Task completed by {agent_name} (no artifacts returned)"

        except Exception as e:
            error_msg = f"Error communicating with {agent_name}: {str(e)}"
            return error_msg

    def _create_structured_task(self, agent_name: str, task: str, task_id: str) -> str:
        timestamp = datetime.now().isoformat()

        task_templates = {
            "GraphQL Query Agent": f"GRAPHQL QUERY REQUEST\nTask ID: {task_id}\nTimestamp: {timestamp}\n\n{task}",
            "GraphQL_Schema_Mapping_Agent": f"SCHEMA MAPPING REQUEST\nTask ID: {task_id}\nTimestamp: {timestamp}\n\n{task}",
            "Dashboard_Visualization_Agent": f"VISUALIZATION REQUEST\nTask ID: {task_id}\nTimestamp: {timestamp}\n\n{task}",
            "Trace Pruning Agent": f"TRACE ANALYSIS REQUEST\nTask ID: {task_id}\nTimestamp: {timestamp}\n\n{task}",
        }

        return task_templates.get(agent_name, f"REQUEST\nTask ID: {task_id}\nTimestamp: {timestamp}\n\n{task}")

    def get_available_agents(self) -> Dict[str, str]:
        """Get currently available agents."""
        return {name: card.description for name, card in self.cards.items()}


def _get_initialized_orchestrator_sync():
    async def _async_main():
        agent_urls = get_agent_urls()
        orchestrator_instance = await SolisDALOrchestrator.create(agent_urls)
        return orchestrator_instance._agent

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_async_main())
    # `adk web` imports this module inside its running event loop, on the first request. Running
    # the set-up there (nest_asyncio lets asyncio.run nest) can corrupt the server's loop and kill
    # it ("IndexError: pop from an empty deque"). So run it on a fresh loop in its own thread.
    # The agent connections it creates open their HTTP connections only when first used.
    import concurrent.futures

    def _in_own_loop():
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(_async_main())
        finally:
            loop.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_in_own_loop).result()


root_agent = _get_initialized_orchestrator_sync()

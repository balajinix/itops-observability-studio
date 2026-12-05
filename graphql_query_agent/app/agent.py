import os
import json
import logging
import re
import asyncio
import time
from datetime import datetime
from typing import Any, AsyncIterable, Dict, List, Literal, Optional
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError

import numpy as np
import requests
from dotenv import load_dotenv
from pydantic import BaseModel, Field
from sentence_transformers import SentenceTransformer

from langchain_core.tools import StructuredTool
from langchain_core.runnables import RunnableConfig
from langchain_litellm import ChatLiteLLM
from langgraph.prebuilt import create_react_agent
from langgraph.store.memory import InMemoryStore

from agent_analytics.instrumentation import agent_analytics_sdk
agent_analytics_sdk.initialize_logging(
    logs_dir_path="./logs/analytics",
    log_filename="graphql_query_agent"
)

logging.basicConfig(level=logging.DEBUG, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')
logger = logging.getLogger(__name__)

perf_logger = logging.getLogger("performance")
perf_logger.setLevel(logging.INFO)

# Timeouts
HEARTBEAT_EVERY_SEC = 2
MAX_WAIT_SEC = 120
LLM_TIMEOUT_SEC = 60
SCHEMA_RETRIEVAL_TIMEOUT = 15
# One schema slice per root field, cut from the schema the Solis GraphQL server validates
# against (graphql_server: npm run build:slices), so the model only sees fields that exist.
SCHEMA_DIR = os.getenv("GRAPHQL_SCHEMA_DIR", "../graphql_server/schema/slices")
SCHEMA_FILE_CHARS = int(os.getenv("GRAPHQL_SCHEMA_FILE_CHARS", "16000"))
SCHEMA_TOP_K = int(os.getenv("GRAPHQL_SCHEMA_TOP_K", "3"))
SCHEMA_TOTAL_CHARS = int(os.getenv("GRAPHQL_SCHEMA_TOTAL_CHARS", "36000"))
MAX_REPAIRS = int(os.getenv("GRAPHQL_MAX_REPAIRS", "2"))
RESULT_PREVIEW_CHARS = 3000
# Retrieval adds this to the similarity of a root field whose answers come from data (recorded
# or simulated) rather than from generated values, read from the slices' _sources.json. Set to
# 0 to rank by similarity alone.
SCHEMA_BACKED_BONUS = float(os.getenv("GRAPHQL_SCHEMA_BACKED_BONUS", "0.1"))
# Root fields that log in or manage credentials are never useful for answering a question.
SKIP_ROOT_FIELDS = re.compile(r"login|logout|authenticate|authorize|token|apikey|sso|refresh", re.I)
# Product prefixes in the combined schema, spelled out so that embeddings can match them.
PRODUCT_WORDS = {
    "instana": "Instana application performance monitoring, applications, services, endpoints, calls, latency",
    "turbo": "Turbonomic resource management, entities, market actions, resize, scale, recommendations",
    "concert": "Concert security, vulnerabilities, CVEs, exposures, application risk",
    "apptio": "Apptio cloud cost, budgets, clusters, EC2 recommendations",
    "wxo": "watsonx Orchestrate, chat runs, threads, skills, agents",
    "itbench": "ITBench incident estate: ServiceNow incidents, Instana alerts and events, services, "
               "endpoints, distributed traces, infrastructure snapshots, Kubernetes clusters, "
               "pods, nodes and deployments of the OpenTelemetry demo",
    "itom": "ITOM estate (the IBM Concert estate) of robot-shop, airline and green-airline: Turbonomic entities and resize, "
            "scale and suspend actions, Concert applications, vulnerabilities, CVE findings, "
            "exposures, certificates, remediation actions and resilience scores, Instana "
            "application perspectives, events and SLOs, Kubernetes clusters and pods",
}

load_dotenv()

def log_timing(operation_name: str):
    """Decorator to log timing of operations."""
    def decorator(func):
        if asyncio.iscoroutinefunction(func):
            async def async_wrapper(*args, **kwargs):
                start_time = time.time()
                perf_logger.info(f"🟡 STARTING: {operation_name}")
                try:
                    result = await func(*args, **kwargs)
                    elapsed = time.time() - start_time
                    perf_logger.info(f"🟢 COMPLETED: {operation_name} in {elapsed:.3f}s")
                    return result
                except Exception as e:
                    elapsed = time.time() - start_time
                    perf_logger.error(f"🔴 FAILED: {operation_name} after {elapsed:.3f}s - {e}")
                    raise
            return async_wrapper
        else:
            def sync_wrapper(*args, **kwargs):
                start_time = time.time()
                perf_logger.info(f"🟡 STARTING: {operation_name}")
                try:
                    result = func(*args, **kwargs)
                    elapsed = time.time() - start_time
                    perf_logger.info(f"🟢 COMPLETED: {operation_name} in {elapsed:.3f}s")
                    return result
                except Exception as e:
                    elapsed = time.time() - start_time
                    perf_logger.error(f"🔴 FAILED: {operation_name} after {elapsed:.3f}s - {e}")
                    raise
            return sync_wrapper
    return decorator

class ResponseFormat(BaseModel):
    status: Literal["input_required", "completed", "error"] = "completed"
    message: str
    graphql_query: Optional[str] = None
    title: Optional[str] = None
    report: Optional[str] = None

class ToolConverter:
    @staticmethod
    def to_langchain_tool(fn):
        return StructuredTool.from_function(
            func=fn,
            description="Execute a GraphQL query against the Solis GraphQL endpoint"
        )

@log_timing("GraphQL_Query_Execution")
def execute_graphql_query(query: str = None, args: list = None, kwargs: dict = None) -> str:
    """
    Execute a GraphQL query against the Solis GraphQL endpoint (GRAPHQL_ENDPOINT).

    Args:
        query: The GraphQL query string to execute (direct call)
        args: List of arguments (for LangChain tool calling)
        kwargs: Dict of keyword arguments (for LangChain tool calling)

    Returns:
        JSON string containing the query results or error information
    """
    # Handle both direct calls and LangChain tool calls
    if query is None and kwargs and 'query' in kwargs:
        query = kwargs['query']
    elif query is None:
        return json.dumps({"error": "No query provided"})

    logger.info(f"GraphQL Query Request: {query[:100]}...")

    # The Solis GraphQL server (graphql_server/, Apollo) replaces the deprecated StepZen endpoint.
    url = os.getenv("GRAPHQL_ENDPOINT", "http://127.0.0.1:4000/")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    token = os.getenv("GRAPHQL_AUTH_TOKEN")
    if token:
        headers["Authorization"] = f"apikey {token}"

    start_time = time.time()
    try:
        logger.info("Making HTTP request to GraphQL endpoint...")
        res = requests.post(url=url, json={"query": query}, headers=headers, timeout=30)
        request_time = time.time() - start_time
        logger.info(f"HTTP request completed in {request_time:.3f}s, status: {res.status_code}")

        # GraphQL servers answer a query they cannot validate with HTTP 400 and a JSON body
        # that names the bad field. Keep that body, since the repair loop needs the message.
        try:
            response_data = res.json()
        except ValueError:
            res.raise_for_status()
            raise
        if res.status_code >= 400 and "errors" not in response_data:
            res.raise_for_status()

        logger.info(f"GraphQL response received: {len(str(response_data))} chars")
        return json.dumps(response_data)
    except requests.exceptions.Timeout:
        logger.error("GraphQL request timed out")
        return json.dumps({"error": "GraphQL query timed out"})
    except Exception as e:
        logger.error(f"GraphQL request failed: {e}")
        return json.dumps({"error": str(e)})


@log_timing("Schema_Index_Building")
def build_schema_index(base_schema_dir: str) -> Dict[str, str]:
    """Load GraphQL schemas with detailed logging."""
    logger.info(f"📁 Building schema index from: {base_schema_dir}")
    
    schema_map: Dict[str, str] = {}
    if not os.path.exists(base_schema_dir):
        logger.warning(f"⚠️ Schema directory does not exist: {base_schema_dir}")
        return schema_map

    file_count = 0
    total_size = 0
    
    for root, _dirs, files in os.walk(base_schema_dir):
        for file in files:
            if not file.endswith(".graphql"):
                continue
                
            file_path = os.path.join(root, file)
            logger.debug(f"📄 Reading schema file: {file}")
            
            try:
                with open(file_path, "r", encoding="utf-8") as fh:
                    content = fh.read()
                    # Much more aggressive size limit
                    if len(content) > SCHEMA_FILE_CHARS:
                        original_size = len(content)
                        content = content[:SCHEMA_FILE_CHARS] + "\n# ... (truncated)"
                        logger.info(f" Truncated {file} from {original_size} to {SCHEMA_FILE_CHARS} chars")
                    relative_path = os.path.relpath(file_path, base_schema_dir)
                    schema_map[relative_path] = content
                    file_count += 1
                    total_size += len(content)
                    
            except Exception as exc:
                logger.warning("Failed to read %s: %s", file_path, exc)

    logger.info(f"Schema index built: {file_count} files, {total_size:,} total chars")
    return schema_map

def split_camel_case(name: str) -> str:
    """Convert CamelCaseName -> Camel Case Name."""
    spaced = re.sub("([A-Z][a-z]+)", r" \1", re.sub("([A-Z]+)", r" \1", name))
    return " ".join(spaced.split())

def slice_text(root: str, content: str) -> str:
    """The text retrieval embeds for one root field: its product, its name split into words,
    its own description from the slice, and what the product covers.

    An itom_<product>_* field is embedded under its product (Concert, Turbonomic, Instana),
    so that it competes with that product's other fields for a question that names it.
    """
    product, _, rest = root.partition("_")
    words = PRODUCT_WORDS.get(product, "")
    if product == "itom":
        sub, _, tail = rest.partition("_")
        if sub in PRODUCT_WORDS and tail:
            product, rest, words = sub, tail, f"{PRODUCT_WORDS[sub]}, ITOM estate, IBM Concert estate"
    name = split_camel_case(rest.lstrip("_").replace("_", " "))
    # The field's own description, the quoted line before its signature in the slice.
    desc = re.search(r'type Query \{\s*"([^"\n]+)"', content)
    return f"{product} {name}. {desc.group(1) + ' ' if desc else ''}{words}"

# Tools
logger.info("Creating GraphQL query tool...")
execute_graphql_query_tool = ToolConverter.to_langchain_tool(execute_graphql_query)
TOOLS = [execute_graphql_query_tool]
logger.info(f"Tools created: {len(TOOLS)} tools available")

QUERY_GEN_PROMPT = """You are a GraphQL expert. Generate a query for this schema and request.

Schema:
{schema}

Request: {query}

Rules:
- Use only root fields, arguments and fields that appear in the schema above. Root query
  fields start with a product prefix, such as turbo_marketActions or instana_applications.
- Supply every required argument. For a required token argument, pass an empty string.
- For instana_applications: no boundaryScope/label unless app name specified
- Default timeframe: May 2025
- Keep query minimal

Response format:
### GraphQL Query
```graphql
[your query]
```

### Title
[brief title]

### Report
[one sentence explanation]
"""

class GraphQLQueryAgent:
    """LangGraph ReAct agent for GraphQL query generation."""

    SUPPORTED_CONTENT_TYPES = ["text", "text/plain"]

    def __init__(
        self,
        base_schema_dir: str = SCHEMA_DIR,
        model_name: Optional[str] = None,
        results_dir: str = "./data/results",
    ) -> None:
        logger.info("Initializing GraphQLQueryAgent...")
        start_time = time.time()
        
        os.makedirs(results_dir, exist_ok=True)

        # Check environment variables
        logger.info("Checking environment variables...")
        # QUERY_LLM_MODEL set to a LiteLLM name (for example vertex_ai/gemini-3.5-flash) uses
        # that model instead of watsonx; Vertex AI reads VERTEXAI_PROJECT and VERTEXAI_LOCATION.
        required_env = [] if os.getenv("QUERY_LLM_MODEL") else ["WATSONX_API_KEY", "WATSONX_URL", "WATSONX_PROJECT_ID"]
        missing = [v for v in required_env if not os.getenv(v)]
        if missing:
            logger.error(f"Missing WatsonX env vars: {missing}")
            raise ValueError(f"Missing WatsonX env vars: {missing}")
        
        logger.info("All required environment variables found")

        # Initialize LLM
        # Read at call time: the .env is loaded after this module is imported.
        model_name = model_name or os.getenv("WATSONX_MODEL", "meta-llama/llama-3-3-70b-instruct")
        self._initialize_llm(model_name)
        
        # Initialize LangGraph
        self._initialize_langgraph()
        
        # Initialize schema components
        self._initialize_schema_components(base_schema_dir)

        # Thread pool for CPU-bound operations
        self.executor = ThreadPoolExecutor(max_workers=2)
        logger.info("🧵 Thread pool executor created")

        elapsed = time.time() - start_time
        logger.info(f"🎉 GraphQLQueryAgent initialization completed in {elapsed:.3f}s")

    @log_timing("LLM_Initialization")
    def _initialize_llm(self, model_name: str):
        """Initialize LLM with detailed logging."""
        logger.info(f"🤖 Initializing LLM with model: {model_name}")
        other = os.getenv("QUERY_LLM_MODEL")
        if other:
            logger.info(f"🏷️ Using model identifier: {other}")
            self.model = ChatLiteLLM(model=other, temperature=0.0, max_tokens=1500,
                                     request_timeout=LLM_TIMEOUT_SEC, max_retries=1)
            return
        
        # Log environment details (without exposing secrets)
        watsonx_url = os.getenv("WATSONX_URL")
        watsonx_project = os.getenv("WATSONX_PROJECT_ID")
        logger.info(f"🔗 WatsonX URL: {watsonx_url}")
        logger.info(f"📋 WatsonX Project: {watsonx_project}")
        
        # Use correct WatsonX model format
        watsonx_model = f"watsonx/{model_name}"
        logger.info(f"🏷️ Using model identifier: {watsonx_model}")

        try:
            self.model = ChatLiteLLM(
                model=watsonx_model,
                temperature=0.0,
                max_tokens=1500,
                litellm_params={
                    "api_key": os.getenv("WATSONX_API_KEY"),
                    "api_base": os.getenv("WATSONX_URL"),
                    "project_id": os.getenv("WATSONX_PROJECT_ID"),
                    "timeout": LLM_TIMEOUT_SEC,
                    "max_retries": 1,
                },
            )
            logger.info(f"✅ ChatLiteLLM initialized successfully")
            
            # Test if we can access the model (without making a full call)
            logger.info("🧪 Testing LLM accessibility...")
            
        except Exception as e:
            logger.error(f"❌ LLM initialization failed: {e}")
            logger.error(f"📊 Error type: {type(e).__name__}")
            raise

    @log_timing("LangGraph_Initialization") 
    def _initialize_langgraph(self):
        """Initialize LangGraph with detailed logging."""
        logger.info("🕸️ Initializing LangGraph ReAct agent...")
        
        try:
            self.graph = create_react_agent(
                model=self.model,
                tools=TOOLS,
                store=InMemoryStore(),
                version="v2",
            )
            logger.info("✅ LangGraph ReAct agent created successfully")
        except Exception as e:
            logger.error(f"❌ LangGraph initialization failed: {e}")
            raise

    @log_timing("Schema_Components_Initialization")
    def _initialize_schema_components(self, base_schema_dir: str):
        """Initialize schema-related components."""
        logger.info("📚 Initializing schema components...")
        
        # Initialize sentence transformer
        logger.info("🧠 Loading sentence transformer model...")
        try:
            self.sentence_transformer = SentenceTransformer("all-mpnet-base-v2")
            logger.info("✅ Sentence transformer loaded")
        except Exception as e:
            logger.error(f"❌ Sentence transformer loading failed: {e}")
            raise
        
        # Load schemas
        self.schema_dir = base_schema_dir
        self.schema_map = build_schema_index(base_schema_dir)
        
        # Pre-compute embeddings
        self._precompute_schema_embeddings()

    @log_timing("Schema_Embeddings_Precomputation")
    def _precompute_schema_embeddings(self):
        """Embed one short description per root field, for retrieval by similarity."""
        self._schema_paths = [p for p in self.schema_map
                              if not SKIP_ROOT_FIELDS.search(os.path.basename(p))]
        texts = [slice_text(os.path.basename(p).replace(".graphql", ""), self.schema_map[p])
                 for p in self._schema_paths]
        if texts:
            self._schema_embeddings = self.sentence_transformer.encode(
                texts, show_progress_bar=False, normalize_embeddings=True)
        else:
            self._schema_embeddings = np.zeros((0, 1))
        sources_file = os.path.join(self.schema_dir, "_sources.json")
        sources = json.load(open(sources_file)) if os.path.exists(sources_file) else {}
        self._schema_bonus = np.array([
            SCHEMA_BACKED_BONUS if sources.get(os.path.basename(p).replace(".graphql", ""), "generated") != "generated"
            else 0.0 for p in self._schema_paths])
        logger.info(f"Embedded {len(texts)} root-field schemas from {SCHEMA_DIR}")

    @log_timing("Schema_Retrieval")
    def _find_relevant_schema(self, question: str, k: int = SCHEMA_TOP_K) -> str:
        """Return the schema files of the root fields closest to the question."""
        if not self._schema_paths:
            return ""
        q = self.sentence_transformer.encode([question], show_progress_bar=False,
                                             normalize_embeddings=True)[0]
        scores = self._schema_embeddings @ q + self._schema_bonus
        best = np.argsort(-scores)[:k]
        parts, total = [], 0
        for i in best:
            path = self._schema_paths[i]
            root = os.path.basename(path).replace(".graphql", "")
            logger.info(f"Schema match {root}: {scores[i]:.3f}")
            text = f"# Root query field: {root}\n{self.schema_map[path]}"
            if parts and total + len(text) > SCHEMA_TOTAL_CHARS:
                break
            parts.append(text)
            total += len(text)
        self.last_schema_fields = [os.path.basename(self._schema_paths[i]).replace(".graphql", "")
                                   for i in best[:len(parts)]]
        return "\n\n".join(parts)

    @log_timing("Generate_Execute_Repair")
    def _run_sync(self, schema: str, question: str) -> tuple[str, str, str, Dict[str, Any]]:
        """Generate a query, run it on the GraphQL server, and repair it from the server's errors.

        The loop is in code rather than left to the model, so every answer the agent returns
        has been run against the server.
        """
        request = question
        gql, title, report, result = "", "Error", "", {}
        for attempt in range(MAX_REPAIRS + 1):
            gql, title, report = self._generate(schema, request)
            if not gql:
                return gql, title, report, result
            try:
                result = json.loads(execute_graphql_query(gql))
            except Exception as e:
                result = {"error": str(e)}
            errors = result.get("errors") or ([{"message": result["error"]}] if "error" in result else [])
            if not errors:
                logger.info(f"Query ran on attempt {attempt + 1}")
                return gql, title, report, result
            messages = "; ".join(str(e.get("message", e))[:300] for e in errors[:5])
            logger.info(f"Query attempt {attempt + 1} failed on the server: {messages}")
            request = (f"{question}\n\nYour previous query was:\n```graphql\n{gql}\n```\n"
                       f"The GraphQL server rejected it with these errors: {messages}\n"
                       "Write a corrected query that uses only fields in the schema.")
        return gql, title, report, result

    @log_timing("LangGraph_Sync_Execution")
    def _generate(self, schema: str, question: str) -> tuple[str, str, str]:
        """Synchronous execution with detailed logging."""
        logger.info("Starting synchronous LangGraph execution...")
        
        prompt = QUERY_GEN_PROMPT.format(schema=schema, query=question)
        prompt_size = len(prompt)
        logger.info(f"Prompt size: {prompt_size:,} chars")
        
        inputs = {"messages": [("user", prompt)]}
        cfg = RunnableConfig(recursion_limit=5)  # Reduced from 100, then 10
        
        try:
            logger.info("🏃 Starting LangGraph stream...")
            event_count = 0
            
            events = []
            for event in self.graph.stream(inputs, stream_mode="values", config=cfg):
                event_count += 1
                events.append(event)
                logger.debug(f"📥 Received event #{event_count}")
                
                # Log the content of each event for debugging
                if "messages" in event and event["messages"]:
                    last_message = event["messages"][-1]
                    if hasattr(last_message, "content"):
                        content_preview = str(last_message.content)[:100]
                        logger.debug(f"   Content preview: {content_preview}...")
                        
                        # Check if we have a GraphQL query in this event
                        if "```graphql" in str(last_message.content):
                            logger.info("Found GraphQL query in event!")
            
            logger.info(f"LangGraph execution completed with {event_count} events")
            return self._extract_final(events)
            
        except Exception as e:
            logger.error(f"LangGraph execution failed: {e}")
            logger.error(f"Error type: {type(e).__name__}")
            return "", "Error", f"Failed to generate query: {str(e)}"

    @staticmethod
    def _extract_final(events) -> tuple[str, str, str]:
        """Extract final result from LangGraph events with logging."""
        logger.info(f"🔍 Extracting final result from {len(events)} events...")
        
        for i, ev in enumerate(events[::-1]):  # Check from last event backwards
            logger.debug(f"🔍 Checking event #{len(events) - i}")
            
            if "messages" not in ev or not ev["messages"]:
                continue
                
            msg = ev["messages"][-1]
            if not hasattr(msg, "content"):
                continue
                
            content = msg.content
            logger.debug(f"📄 Message content length: {len(content)} chars")
            
            if "```graphql" in content:
                logger.info("✅ Found GraphQL query block!")
                
                # Extract GraphQL query
                gql_match = re.search(r"```graphql(.*?)```", content, re.S)
                gql = gql_match.group(1).strip() if gql_match else ""
                
                # Extract title (more flexible patterns)
                title_match = re.search(r"(?:Title|title):\s*(.+?)(?:\n|$)", content)
                title = title_match.group(1).strip() if title_match else "GraphQL Query"
                
                # Extract report (more flexible patterns)
                report_match = re.search(r"(?:Report|report):\s*(.+?)(?:\n|$)", content)
                report = report_match.group(1).strip() if report_match else "Query generated"
                
                if gql:  # Only return if we found a GraphQL query
                    return gql, title, report
        
        return "", "", ""

    def invoke(self, query: str, _context_id: str) -> Dict[str, Any]:
        """Synchronous invocation with detailed logging."""
        logger.info(f"Invoke called with query: {query}")
        overall_start = time.time()
        
        try:
            schema = self._find_relevant_schema(query)
            gql, title, report, result = self._run_sync(schema, query)
            
            elapsed = time.time() - overall_start
            logger.info(f"⏱️ Total invoke time: {elapsed:.3f}s")
            
            if gql:
                logger.info("✅ Invoke successful")
                return {
                    "graphql_query": gql,
                    "title": title,
                    "report": report,
                    "result": result,
                    "data_source": (result.get("extensions") or {}).get("solisDataSource"),
                    "status": "completed" if not result.get("errors") and "error" not in result else "error",
                    "elapsed_seconds": elapsed
                }
            else:
                logger.warning("⚠️ Invoke completed but no query generated")
                return {
                    "status": "error",
                    "message": "Failed to generate query",
                    "elapsed_seconds": elapsed
                }
        except Exception as e:
            elapsed = time.time() - overall_start
            logger.error(f"❌ Invoke failed after {elapsed:.3f}s: {e}")
            return {
                "status": "error",
                "message": f"Invoke failed: {str(e)}",
                "elapsed_seconds": elapsed
            }

    @log_timing("Agent_Stream_Total")
    async def stream(self, query: str, context_id: str) -> AsyncIterable[Dict[str, Any]]:
        """Optimized streaming with detailed logging."""
        logger.info(f"Stream started for query: {query}")
        logger.info(f"Context ID: {context_id}")
        start_time = asyncio.get_event_loop().time()
        
        # Very fast schema retrieval
        yield {"is_task_complete": False, "content": "Finding schema..."}
        
        try:
            schema = await asyncio.wait_for(
                asyncio.get_event_loop().run_in_executor(
                    self.executor, self._find_relevant_schema, query
                ),
                timeout=SCHEMA_RETRIEVAL_TIMEOUT
            )
            
            schema_time = asyncio.get_event_loop().time() - start_time
            logger.info(f"Schema retrieval completed in {schema_time:.3f}s")
            
        except asyncio.TimeoutError:
            logger.error("Schema retrieval timed out")
            yield {
                "is_task_complete": True,
                "content": "Schema retrieval timed out. Please try again.",
            }
            return

        yield {"is_task_complete": False, "content": "Generating GraphQL query..."}

        # Query generation
        try:
            gql, title, report, result = await asyncio.wait_for(
                asyncio.get_event_loop().run_in_executor(
                    self.executor, self._run_sync, schema, query
                ),
                timeout=MAX_WAIT_SEC
            )
            
            elapsed = asyncio.get_event_loop().time() - start_time
            logger.info(f"Stream completed in {elapsed:.3f}s")
            
            if gql:
                errors = result.get("errors") or ([{"message": result["error"]}] if "error" in result else [])
                source = (result.get("extensions") or {}).get("solisDataSource") or {}
                data_json = json.dumps(result.get("data"), indent=1)
                preview = data_json if len(data_json) <= RESULT_PREVIEW_CHARS else (
                    data_json[:RESULT_PREVIEW_CHARS] + "\n... (truncated)")
                if errors:
                    status = "The GraphQL server rejected the query: " + "; ".join(
                        str(e.get("message", e))[:300] for e in errors[:3])
                else:
                    status = "Data source: " + (", ".join(f"{k} = {v}" for k, v in source.items())
                                                or "unknown")
                full_response = (
                    f"**Query answered in {elapsed:.1f}s**\n\n"
                    f"### GraphQL Query\n```graphql\n{gql}\n```\n\n"
                    f"### Result\n{status}\n\n```json\n{preview}\n```\n\n"
                    f"### Title\n{title}\n\n"
                    f"### Report\n{report}"
                )

                yield {
                    "is_task_complete": True,
                    "content": full_response,
                    "graphql_query": gql,
                    "title": title,
                    "report": report,
                    "query_result": json.dumps(result),
                    "data_source": json.dumps(source),
                    "elapsed_seconds": elapsed
                }
            else:
                yield {
                    "is_task_complete": True,
                    "content": f"Failed to generate query after {elapsed:.1f}s. {report}",
                }
                
        except asyncio.TimeoutError:
            elapsed = asyncio.get_event_loop().time() - start_time
            logger.error(f"Query generation timed out after {elapsed:.3f}s")
            yield {
                "is_task_complete": True,
                "content": f"Timeout after {elapsed:.1f}s. Please try a simpler query.",
            }
        except Exception as e:
            elapsed = asyncio.get_event_loop().time() - start_time
            logger.error(f"Stream error after {elapsed:.1f}s: {e}")
            yield {
                "is_task_complete": True,
                "content": f"Error after {elapsed:.1f}s: {str(e)}",
            }

# Test function for debugging
async def test_agent_detailed():
    """Detailed test function to see what's happening."""
    logger.info("Starting detailed agent test...")
    
    try:
        agent = GraphQLQueryAgent()
        logger.info("Agent created successfully")
    except Exception as e:
        logger.error(f"Agent creation failed: {e}")
        return
    
    test_query = "Get all applications from Instana"
    logger.info(f"Testing with query: {test_query}")
    
    try:
        overall_start = time.time()
        step_count = 0
        
        async for result in agent.stream(test_query, "debug-test"):
            step_count += 1
            elapsed = time.time() - overall_start
            
            content = result.get('content', '')
            is_complete = result.get('is_task_complete', False)
            
            logger.info(f"Step #{step_count} at {elapsed:.3f}s - Complete: {is_complete}")
            logger.info(f"Content: {content[:100]}...")
            
            if is_complete:
                logger.info(f"Test completed in {elapsed:.3f}s after {step_count} steps")
                
                if result.get('graphql_query'):
                    logger.info(f"GraphQL query generated: {len(result['graphql_query'])} chars")
                else:
                    logger.warning("No GraphQL query in final result")
                break
                
    except Exception as e:
        logger.error(f"Test failed: {e}")

if __name__ == "__main__":
    # Set up detailed logging for the test
    logging.getLogger().setLevel(logging.DEBUG)
    asyncio.run(test_agent_detailed())

import os
import sys
import json
import logging
import glob
import pandas as pd
from datetime import datetime
from typing import Dict, Any, List, Optional

from fastapi import FastAPI, HTTPException, Body
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from dotenv import load_dotenv
load_dotenv()

sys.path.append(os.path.abspath("./agents"))

from agents.llm_agent import LLMAgent
from agents.graphql_query_agent import GraphQLQueryAgent
from agents.graphql_query_agent_langgraph import ReActGraphQLQueryAgent
from agents.dataviz_agent import process_multiple_jsons, list_json_files, convert_json_to_csv_string
from agents.schema_mapping_agent import GraphQLMappingAgent
from agents.cache_agent import GraphQLCacheAgent

from helper import (
    sanitize_query_for_dirname,
    load_plan_json,
    find_plan_for_query,
    load_viz_cache,
    save_viz_cache,
    execute_plan_and_save_json,
    clean_graphql_query
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

chat_history = {}

app = FastAPI(
    title="Solis DAL AI API", 
    description="API for accessing Solis GraphQL agent capabilities"
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Adjust for production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# -------------------------------------------------------------------------
# Pydantic Request Models
# -------------------------------------------------------------------------
class VisualizationRequest(BaseModel):
    user_query: str
    session_id: Optional[str] = None
    use_cache: bool = True
    context: Optional[Dict[str, Any]] = {}

class QueryGenerateRequest(BaseModel):
    message: str
    session_id: Optional[str] = None
    context: Optional[Dict[str, Any]] = {}
    variables: Optional[Dict[str, Any]] = {}

class QueryExecuteRequest(BaseModel):
    message: str
    graphql_query: str
    session_id: Optional[str] = None
    variables: Optional[Dict[str, Any]] = {}
    context: Optional[Dict[str, Any]] = {}

class SequencingRequest(BaseModel):
    user_query: str
    session_id: Optional[str] = None
    edit_plan: bool = False
    plan_json: Optional[str] = None
    context: Optional[Dict[str, Any]] = {}

class MappingRequest(BaseModel):
    source_app: str
    target_app: str
    source_types: List[str]
    target_types: List[str]
    session_id: Optional[str] = None

class MappingToolkitRequest(BaseModel):
    query: str
    session_id: Optional[str] = None

class ChatRequest(BaseModel):
    message: str
    session_id: str
    context: Optional[Dict[str, Any]] = {}
    graphql_query: Optional[str] = None

# -------------------------------------------------------------------------
# Pydantic Response Models
# -------------------------------------------------------------------------
class VisualizationQueriesResponse(BaseModel):
    success: bool
    queries: List[str] = []
    error: Optional[str] = None

class VisualizationResponse(BaseModel):
    success: bool
    message: str
    user_query: str
    visualizations: Optional[List[Dict[str, Any]]] = None
    error: Optional[str] = None

class SequencingQueriesResponse(BaseModel):
    success: bool
    queries: List[str] = []
    error: Optional[str] = None

class SequencingPlanResponse(BaseModel):
    success: bool
    message: str
    user_query: Optional[str] = None
    plan: Optional[List[Any]] = None
    plan_json: Optional[str] = None
    error: Optional[str] = None

class SequencingExecuteResponse(BaseModel):
    success: bool
    message: str
    user_query: Optional[str] = None
    plan: Optional[List[Any]] = None
    results: Optional[List[Dict[str, Any]]] = None
    error: Optional[str] = None

class MappingAppsResponse(BaseModel):
    success: bool
    apps: List[str] = []
    error: Optional[str] = None

class MappingAppTypesResponse(BaseModel):
    success: bool
    app: Optional[str] = None
    types: List[str] = []
    message: Optional[str] = None
    error: Optional[str] = None

class MappingGenerateResponse(BaseModel):
    success: bool
    message: str
    source_app: Optional[str] = None
    target_app: Optional[str] = None
    source_schema: Optional[str] = None
    target_schema: Optional[str] = None
    type_matches: Optional[Dict[str, Any]] = None
    field_matches: Optional[Dict[str, Any]] = None
    type_matches_json: Optional[str] = None
    field_matches_json: Optional[str] = None
    error: Optional[str] = None

class MappingToolkitResponse(BaseModel):
    success: bool
    message: str
    source_schema: Optional[str] = None
    target_schema: Optional[str] = None
    matches: Optional[Dict[str, Any]] = None
    error: Optional[str] = None

class ChatResponse(BaseModel):
    response: str
    timestamp: str
    session_id: str
    mapping_data: Optional[Dict[str, Any]] = None
    visualization_data: Optional[Dict[str, Any]] = None
    query_data: Optional[Dict[str, Any]] = None
    csv_data: Optional[str] = None
    error: Optional[str] = None

class QueryGenerateResponse(BaseModel):
    """
    The result of 'Generate' operation.
    """
    success: bool
    error: Optional[str] = None
    #schema_file: Optional[str] = None
    schema_content: Optional[str] = None
    final_graphql: Optional[str] = None
    extracted_vars: Optional[Dict[str, Any]] = None

class ReActQueryGenerateResponse(BaseModel):
    """
    The result of 'ReAct_Generate' operation.
    """
    success: bool
    error: Optional[str] = None
    schema_content: Optional[str] = None
    final_graphql: Optional[str] = None
    report: Optional[str] = None
    title: Optional[str] = None

class QueryExecuteResponse(BaseModel):
    """
    The result of the 'Execute' operation.
    """
    success: bool
    error: Optional[str] = None
    final_graphql: Optional[str] = None
    data: Optional[Dict[str, Any]] = None

# -------------------------------------------------------------------------
# Initialize Agents
# -------------------------------------------------------------------------
auth_token = os.environ.get("GRAPHQL_AUTH_TOKEN")
if not auth_token:
    logger.warning("GRAPHQL_AUTH_TOKEN not found in environment variables")

query_agent = GraphQLQueryAgent(
    base_schema_dir="./data/graphql",
    service_name="WATSONX",
    model_name="ibm/granite-3-2-8b-instruct",
    graphql_endpoint="https://watzen.us-east-a.ibm.stepzen.net/solis-dal/federated-all/graphql",
    auth_token=auth_token
)

react_query_agent = ReActGraphQLQueryAgent(
    base_schema_dir="./data/graphql",
    service_name="WATSONX",
    model_name = "watsonx/mistralai/mistral-large",
    graphql_endpoint="https://watzen.us-east-a.ibm.stepzen.net/solis-dal/federated-all/graphql",
    auth_token=auth_token
)

# GraphQL Mapping Agent
app_names = ["Instana", "Turbonomic", "Concert"]
mapping_agent = GraphQLMappingAgent(
    service_name="WATSONX",
    model_id="ibm/granite-3-2-8b-instruct",
    max_new_tokens=12800,
    data_directory="./data",
    app_names=app_names,
    chroma_directory="./data/chroma_dir"
)

cache_agent = GraphQLCacheAgent(
    cache_dir="./data/cache",
    cache_file="graphql_query_cache.json"
)

# -------------------------------------------------------------------------
# Visualization Endpoints
# -------------------------------------------------------------------------
@app.get("/api/visualization/queries", response_model=VisualizationQueriesResponse)
async def get_visualization_queries():
    """
    Get the list of available visualization queries from the plan.json file.
    """
    try:
        plan_data = load_plan_json()
        user_queries_list = list(plan_data.keys())
        return VisualizationQueriesResponse(
            success=True,
            queries=user_queries_list
        )
    except Exception as e:
        logger.error(f"Error getting visualization queries: {e}")
        return VisualizationQueriesResponse(
            success=False,
            error=str(e),
            queries=[]
        )

@app.post("/api/visualization/generate", response_model=VisualizationResponse)
async def generate_visualization(request: VisualizationRequest):
    """
    Generate visualizations for a specific query.
    """
    try:
        user_query = request.user_query.strip()
        if not user_query:
            return VisualizationResponse(
                success=False,
                message="No query provided",
                user_query="",
                error="Please provide a valid query"
            )
        
        logger.info(f"Generating visualization for query: {user_query}")
        
        # Load plan data
        plan_data = load_plan_json()
        plan_steps = find_plan_for_query(user_query, plan_data)
        
        if not plan_steps:
            return VisualizationResponse(
                success=False,
                message=f"No plan steps found for query: {user_query}",
                user_query=user_query,
                error="Query not found in plan.json"
            )
        
        # Set up directories
        query_dir_part = sanitize_query_for_dirname(user_query, max_words=5)
        base_dir = f"./data/dataviz/{query_dir_part}"
        cache_file = "./data/cache/dataviz_cache.json"
        
        # Load cache
        viz_cache = load_viz_cache(cache_file)
        cache_info = viz_cache.get(user_query, {})
        
        # Check if we can use cached results
        use_cached = request.use_cache and "images_dir" in cache_info and os.path.isdir(cache_info["images_dir"])
        
        visualization_results = []
        
        if use_cached:
            logger.info(f"Using cached visualizations for query: {user_query}")
            images_dir = cache_info["images_dir"]
            
            # Collect results from cached files
            for idx, step in enumerate(plan_steps, start=1):
                description = step.get("description", f"Step {idx}")
                csv_file = os.path.join(images_dir, f"step_{idx}.csv")
                
                step_result = {
                    "step": idx,
                    "description": description,
                    "csv_path": csv_file if os.path.exists(csv_file) else None,
                    "images": []
                }
                
                if os.path.exists(csv_file):
                    try:
                        df = pd.read_csv(csv_file)
                        step_result["data_preview"] = df.head(5).to_dict(orient="records")
                        step_result["columns"] = df.columns.tolist()
                    except Exception as e:
                        logger.error(f"Error reading CSV: {e}")
                
                image_files = sorted(glob.glob(os.path.join(images_dir, f"step_{idx}_*.png")))
                if image_files:
                    step_result["images"] = [
                        {"path": img, "filename": os.path.basename(img)}
                        for img in image_files
                    ]
                
                visualization_results.append(step_result)
        else:
            logger.info(f"Generating new visualizations for query: {user_query}")
            
            # Create directories
            os.makedirs(base_dir, exist_ok=True)
            json_dir = os.path.join(base_dir, "json")
            os.makedirs(json_dir, exist_ok=True)
            
            # Execute plan and save JSON
            json_files = execute_plan_and_save_json(plan_steps, output_dir=json_dir)
            if not json_files:
                return VisualizationResponse(
                    success=False,
                    message="No JSON files generated",
                    user_query=user_query,
                    error="Failed to generate JSON results from plan steps"
                )
            
            cache_info["json_dir"] = json_dir
            viz_cache[user_query] = cache_info
            
            # Generate visualizations
            images_dir = os.path.join(base_dir, "images")
            os.makedirs(images_dir, exist_ok=True)
            
            try:
                process_multiple_jsons(
                    json_files=list_json_files(json_dir, recursive=False),
                    csv_files_dir=images_dir,
                    output_dir=images_dir,
                    user_query=user_query
                )
                
                cache_info["images_dir"] = images_dir
                viz_cache[user_query] = cache_info
                save_viz_cache(viz_cache, cache_file)
                
                for idx, step in enumerate(plan_steps, start=1):
                    description = step.get("description", f"Step {idx}")
                    csv_file = os.path.join(images_dir, f"step_{idx}.csv")
                    
                    step_result = {
                        "step": idx,
                        "description": description,
                        "csv_path": csv_file if os.path.exists(csv_file) else None,
                        "images": []
                    }
                    
                    if os.path.exists(csv_file):
                        try:
                            df = pd.read_csv(csv_file)
                            step_result["data_preview"] = df.head(5).to_dict(orient="records")
                            step_result["columns"] = df.columns.tolist()
                        except Exception as e:
                            logger.error(f"Error reading CSV: {e}")
                    
                    image_files = sorted(glob.glob(os.path.join(images_dir, f"step_{idx}_*.png")))
                    if image_files:
                        step_result["images"] = [
                            {"path": img, "filename": os.path.basename(img)}
                            for img in image_files
                        ]
                    
                    visualization_results.append(step_result)
                
            except Exception as e:
                logger.error(f"Error generating visualizations: {e}")
                return VisualizationResponse(
                    success=False,
                    message=f"Error generating visualizations: {str(e)}",
                    user_query=user_query,
                    error=str(e)
                )
        
        return VisualizationResponse(
            success=True,
            message="Visualizations generated successfully",
            user_query=user_query,
            visualizations=visualization_results
        )
        
    except Exception as e:
        logger.error(f"Error in visualization endpoint: {e}")
        return VisualizationResponse(
            success=False,
            message=f"Error processing visualization request: {str(e)}",
            user_query=request.user_query,
            error=str(e)
        )

# -------------------------------------------------------------------------
# Mapping Endpoints
# -------------------------------------------------------------------------
@app.get("/api/mapping/apps", response_model=MappingAppsResponse)
async def get_mapping_apps():
    """
    Get the list of available apps for mapping.
    """
    try:
        return MappingAppsResponse(
            success=True,
            apps=app_names
        )
    except Exception as e:
        logger.error(f"Error getting mapping apps: {e}")
        return MappingAppsResponse(
            success=False,
            error=str(e),
            apps=[]
        )

@app.get("/api/mapping/types/{app_name}", response_model=MappingAppTypesResponse)
async def get_app_types(app_name: str):
    """
    Get the list of types for a specific app.
    """
    try:
        if app_name not in app_names:
            return MappingAppTypesResponse(
                success=False,
                message=f"App '{app_name}' not found",
                error=f"Invalid app name: {app_name}",
                types=[]
            )
        
        if not hasattr(mapping_agent, "data"):
            return MappingAppTypesResponse(
                success=False,
                message="No data loaded in mapping agent",
                error="Mapping agent data not initialized",
                types=[]
            )
        
        types = list(mapping_agent.data[app_name].keys())
        return MappingAppTypesResponse(
            success=True,
            app=app_name,
            types=types
        )
    except Exception as e:
        logger.error(f"Error getting types for app {app_name}: {e}")
        return MappingAppTypesResponse(
            success=False,
            error=str(e),
            types=[]
        )

@app.post("/api/mapping/generate", response_model=MappingGenerateResponse)
async def generate_mapping(request: MappingRequest):
    """
    Generate a mapping between two apps for selected types.
    """
    try:
        src_app = request.source_app
        tgt_app = request.target_app
        
        if src_app not in app_names or tgt_app not in app_names:
            return MappingGenerateResponse(
                success=False,
                message="Invalid app names",
                error=f"One or both app names are invalid: {src_app}, {tgt_app}"
            )
        
        if src_app == tgt_app:
            return MappingGenerateResponse(
                success=False,
                message="Source and target apps must be different",
                error="Cannot map an app to itself"
            )
        
        # Clear previous candidates
        mapping_agent.clear_candidates()
        
        # Add selected types
        for db_type in request.source_types:
            mapping_agent.add_candidate(src_app, db_type)
        
        logger.info(f"Generating mapping from {src_app} to {tgt_app}")
        logger.info(f"Candidate types: {mapping_agent.candidate_dbs}")
        
        try:
            # 1) Generate type matches
            db_matches_str, src_schema_str, dst_schema_str = mapping_agent.generate_type_matches(src_app, tgt_app)
            
            # 2) Refine type matches
            refined_types = mapping_agent.refine_type_matches(src_app, tgt_app, db_matches_str)
            
            # 3) Generate field matches
            fields_str = mapping_agent.generate_field_matches(src_app, tgt_app, refined_types)
            
            # 4) Refine field matches
            refined_fields = mapping_agent.refine_field_matches(src_app, tgt_app, refined_types, fields_str)
            
            # Parse JSON results
            type_matches = json.loads(refined_types)
            field_matches = json.loads(refined_fields)
            
            return MappingGenerateResponse(
                success=True,
                message="Mapping generated successfully",
                source_app=src_app,
                target_app=tgt_app,
                source_schema=src_schema_str,
                target_schema=dst_schema_str,
                type_matches=type_matches,
                field_matches=field_matches,
                type_matches_json=refined_types,
                field_matches_json=refined_fields
            )
        except Exception as e:
            logger.error(f"Error in mapping pipeline: {e}")
            return MappingGenerateResponse(
                success=False,
                message=f"Error in mapping pipeline: {str(e)}",
                error=str(e),
                source_app=src_app,
                target_app=tgt_app
            )
    except Exception as e:
        logger.error(f"Error in mapping endpoint: {e}")
        return MappingGenerateResponse(
            success=False,
            message=f"Error processing request: {str(e)}",
            error=str(e)
        )
    

@app.post("/api/query/generate", response_model=QueryGenerateResponse)
async def generate_graphql_query(request: QueryGenerateRequest):
    """
    Generate a GraphQL query from a natural-language message.
    Steps:
      1) Find relevant schema
      2) Build prompt
      3) LLM -> partial GraphQL
      4) Extract query & variables
      5) Merge user variables
      6) Fill placeholders
      7) Self-reflect (pre-execution)
    Returns final_graphql, extracted_vars, schema info
    """
    user_query = request.message.strip()
    if not user_query:
        return QueryGenerateResponse(success=False, error="No 'message' provided.")

    try:
        # (1) Find relevant schema
        chosen_key, chosen_content = query_agent.find_relevant_schema(user_query)
        if not chosen_content:
            return QueryGenerateResponse(
                success=False,
                error="No relevant schema found for the given query."
            )

        # (2) Build the prompt
        prompt = query_agent.build_prompt(
            user_query=user_query,
            schema_details={"db_id": chosen_key, "schema_content": chosen_content},
            dataset_name="DemoDataset"
        )

        # (3) Generate partial GraphQL
        partial_graphql = query_agent.generate_graphql(prompt)

        # (4) Extract query & variables
        query_text, extracted_vars = query_agent.extract_query_and_variables(partial_graphql)
        if query_text.lower().startswith("graphql query:"):
            query_text = query_text[len("graphql query:"):].strip()

        # (5) Merge user-provided variables
        merged_vars = dict(extracted_vars or {})
        if request.variables:
            merged_vars.update(request.variables)

        # (6) Fill placeholders
        final_graphql = query_agent.slot_fill_arguments(query_text, {})

        # (7) Self-reflect (before actual execution)
        final_graphql = query_agent.self_reflect_before_execution(final_graphql)

        return QueryGenerateResponse(
            success=True,
            #schema_file=chosen_key,
            schema_content=chosen_content,
            final_graphql=final_graphql,
            extracted_vars=merged_vars
        )
    except Exception as e:
        logger.error(f"Error generating GraphQL: {e}")
        return QueryGenerateResponse(success=False, error=str(e))

@app.post("/api/query/react_generate", response_model=ReActQueryGenerateResponse)
async def react_generate_graphql_query(request: QueryGenerateRequest):
    """
    Generate a GraphQL query from a natural-language message using a langgraph ReAct agent.
    Returns final_graphql, schema info and a report on the GraphQL query execution.
    """
    user_query = request.message.strip()
    if not user_query:
        return ReActQueryGenerateResponse(success=False, error="No 'message' provided.")

    try:
        # (1) Find relevant schema
        chosen_keys, chosen_content = react_query_agent.find_relevant_schema(user_query)
        if not chosen_content:
            return ReActQueryGenerateResponse(
                success=False,
                error="No relevant schema found for the given query."
            )

        print("*"*10, "Selected Schemas", "*"*10)
        print(chosen_keys)
        print("*"*10, "Query", "*"*10)
        print(user_query)

        final_graphql, report, title = react_query_agent.run_agent(chosen_content, user_query)

        return ReActQueryGenerateResponse(
            success=True,
            schema_content=chosen_content,
            final_graphql=final_graphql,
            report=report,
            title=title
        )
    
    except Exception as e:
        logger.error(f"Error generating GraphQL: {e}")
        return ReActQueryGenerateResponse(success=False, error=str(e))

@app.post("/api/query/execute", response_model=QueryExecuteResponse)
async def execute_graphql_query(request: QueryExecuteRequest):
    """
    Execute the final GraphQL query. If there's an error,
    do one round of self-reflection and re-try.
    """
    user_query = request.message.strip()
    final_graphql = request.graphql_query.strip()

    if not user_query:
        return QueryExecuteResponse(success=False, error="No 'message' provided.")
    if not final_graphql:
        return QueryExecuteResponse(success=False, error="No 'graphql_query' provided.")

    try:
        # First attempt
        result = query_agent.execute_query(
            user_query=user_query,
            final_graphql=final_graphql,
            user_context=request.context or {},
            variables=request.variables or {}
        )
        if result.get("error"):
            # Attempt reflection
            original_error = result["error"]
            reflection_query = query_agent.self_reflect_on_error(final_graphql, original_error)
            
            # Re-run if reflection yields a different query
            if reflection_query.strip() and reflection_query.strip() != final_graphql.strip():
                second_result = query_agent.execute_query(
                    user_query=user_query,
                    final_graphql=reflection_query,
                    user_context=request.context or {},
                    variables=request.variables or {}
                )
                if not second_result.get("error"):
                    return QueryExecuteResponse(
                        success=True,
                        final_graphql=reflection_query,
                        data=second_result
                    )
                else:
                    return QueryExecuteResponse(
                        success=False,
                        final_graphql=reflection_query,
                        error=f"Reflection attempt also failed: {second_result['error']}"
                    )
            else:
                # Reflection didn't help or didn't produce a new query
                return QueryExecuteResponse(
                    success=False,
                    final_graphql=final_graphql,
                    error=f"Execution error: {original_error}"
                )

        # Success on first attempt
        return QueryExecuteResponse(
            success=True,
            final_graphql=final_graphql,
            data=result
        )
    except Exception as e:
        logger.error(f"Error executing GraphQL: {e}")
        return QueryExecuteResponse(success=False, error=str(e), final_graphql=final_graphql)

def save_to_chat_history(session_id: str, message: ChatResponse):
    if session_id not in chat_history:
        chat_history[session_id] = []
    chat_history[session_id].append(message)

# -------------------------------------------------------------------------
# Chat History Endpoint
# -------------------------------------------------------------------------
@app.get("/api/chat/history", response_model=List[ChatResponse])
async def get_chat_history(session_id: str):
    """
    Retrieve chat history for a specific session
    """
    try:
        # TODO replace this with redis? 
        if session_id not in chat_history:
            return []

        return chat_history[session_id]
    except Exception as e:
        logger.error(f"Error fetching chat history: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch chat history: {str(e)}")

# -------------------------------------------------------------------------
# Chat Reset Endpoint
# -------------------------------------------------------------------------
@app.post("/api/chat/reset", response_model=Dict[str, Any])
async def reset_chat(request: Dict[str, Any] = Body(...)):
    """
    Reset the chat session
    """
    try:
        session_id = request.get("session_id", None)

        if not session_id:
            return {"success": False, "error": "No session_id provided"}

        # Clear the chat history for this session
        if session_id in chat_history:
            chat_history[session_id] = []

        return {"success": True, "message": "Chat session reset successfully"}
    except Exception as e:
        logger.error(f"Error resetting chat: {e}")
        return {"success": False, "error": str(e)}

@app.get("/api/queries/latest", response_model=List[str])
async def get_latest_queries():
    """
    Retrieve all natural language queries from the consolidated cache file
    Returns the queries sorted by timestamp (newest first)
    """
    try:
        cache_file = "./data/cache/graphql_query_cache.json"

        if not os.path.exists(cache_file):
            logger.warning(f"Cache file not found at {cache_file}")
            return []

        with open(cache_file, 'r', encoding='utf-8') as f:
            cache_data = json.load(f)

        queries_with_timestamps = []

        for query, query_data in cache_data.items():
            timestamp_str = query_data.get("timestamp")

            timestamp = None
            if timestamp_str:
                try:
                    timestamp = datetime.fromisoformat(timestamp_str)
                except ValueError:
                    logger.warning(f"Invalid timestamp format for query: {query}")
                    # Use the file modification time as a fallback
                    timestamp = datetime.fromtimestamp(os.path.getmtime(cache_file))
            else:
                # If no timestamp in the data, use file modification time
                timestamp = datetime.fromtimestamp(os.path.getmtime(cache_file))

            queries_with_timestamps.append({
                "query": query,
                "timestamp": timestamp
            })

        # Sort by timestamp, newest first
        sorted_queries = sorted(
            queries_with_timestamps,
            key=lambda x: x["timestamp"] if x["timestamp"] else datetime.min,
            reverse=True
        )

        return [item["query"] for item in sorted_queries]

    except json.JSONDecodeError as e:
        logger.error(f"Error parsing cache file: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to parse cache file: {str(e)}")
    except Exception as e:
        logger.error(f"Error fetching latest queries: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to fetch latest queries: {str(e)}")


@app.post("/api/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """
    Process a chat message by determining which agent to use based on the query content
    """
    try:
        message = request.message.lower()
        timestamp = datetime.now().isoformat()

        # Initialize query_data as None at the beginning to avoid "referenced before assignment" error
        query_data = None
        csv_string = ""

        logger.info(f"Received chat request with message: '{message[:50]}...' (session_id: {request.session_id})")

        # If a direct GraphQL query was provided, execute it directly
        if hasattr(request, 'graphql_query') and request.graphql_query:
            logger.info(f"Executing provided GraphQL query directly: {request.graphql_query[:100]}...")

            # Create execution request
            exe_req = QueryExecuteRequest(
                message=request.message,
                graphql_query=request.graphql_query,
                session_id=request.session_id,
                variables={},  # You could extract variables from context if needed
                context=request.context
            )

            # Execute the query
            exe_resp = await execute_graphql_query(exe_req)

            if exe_resp.success and exe_resp.data:
                csv_string, row_count = convert_json_to_csv_string(exe_resp.data)

                response_text = (
                    f"I executed your query successfully and converted the results to CSV. "
                    f"The CSV contains {row_count} rows of data."
                )
            else:
                response_text = f"I encountered an error executing your GraphQL query: {exe_resp.error}"
                csv_string = ""

            query_data = exe_resp.dict()
            query_data["graphql_query"] = request.graphql_query

            chat_response = ChatResponse(
                response=response_text,
                timestamp=timestamp,
                session_id=request.session_id,
                query_data=query_data,
                csv_data=csv_string
            )
            save_to_chat_history(request.session_id, chat_response)
            return chat_response

        # Check for mapping keywords
        elif any(kw in message for kw in ["mapping", "map", "translate", "conversion", "transform"]):
            logger.info(f"Detected mapping request: '{message[:50]}...'")
            # Extract app names from message if possible
            app_mapping = {
                "instana": "Instana",
                "turbonomic": "Turbonomic",
                "turbo": "Turbonomic",
                "concert": "Concert"
            }

            found_apps = []
            for key, app in app_mapping.items():
                if key in message:
                    found_apps.append(app)

            if len(found_apps) >= 2:
                source_app = found_apps[0]
                target_app = found_apps[1]

                logger.info(f"Mapping from {source_app} to {target_app}")

                # Get available types for these apps
                source_types_resp = await get_app_types(source_app)
                if not source_types_resp.success:
                    response_text = f"I couldn't get types for {source_app}: {source_types_resp.error}"
                    chat_response = ChatResponse(
                        response=response_text,
                        timestamp=timestamp,
                        session_id=request.session_id
                    )
                    save_to_chat_history(request.session_id, chat_response)
                    return chat_response

                source_types = source_types_resp.types[:3]  # limit to first 3 types for a demo
                mapping_request = MappingRequest(
                    source_app=source_app,
                    target_app=target_app,
                    source_types=source_types,
                    target_types=[],
                    session_id=request.session_id
                )

                mapping_response = await generate_mapping(mapping_request)

                if mapping_response.success:
                    type_matches = mapping_response.type_matches or {}
                    response_text = (
                        f"I've generated a mapping from {source_app} to {target_app}.\n\n"
                        f"Here's a summary of the type mappings:\n"
                    )

                    for src_type, matches in type_matches.items():
                        if isinstance(matches, list) and len(matches) > 0:
                            response_text += f"- {src_type} -> {', '.join(matches)}\n"
                        elif isinstance(matches, str):
                            response_text += f"- {src_type} -> {matches}\n"

                    response_text += "\nYou can see the full mapping details in the Mapping tab."
                else:
                    response_text = f"I couldn't generate a mapping: {mapping_response.error}"

                chat_response = ChatResponse(
                    response=response_text,
                    timestamp=timestamp,
                    session_id=request.session_id,
                    mapping_data=mapping_response.dict()
                )
                save_to_chat_history(request.session_id, chat_response)
                return chat_response
            else:
                response_text = (
                    "I understand you're asking about mapping between applications. "
                    "Please specify which applications you want to map (e.g., 'Map Instana types to Turbonomic')."
                )
                chat_response = ChatResponse(
                    response=response_text,
                    timestamp=timestamp,
                    session_id=request.session_id
                )
                save_to_chat_history(request.session_id, chat_response)
                return chat_response

        # Check for visualization keywords
        elif any(kw in message for kw in ["visualize", "visualization", "chart", "graph", "plot", "dashboard"]):
            logger.info(f"Detected visualization request: '{message[:50]}...'")
            plan_data = load_plan_json()
            user_queries_list = list(plan_data.keys())

            # Simple approach: find the first user query that shares a keyword
            best_match = None
            for query in user_queries_list:
                if any(word.lower() in message for word in query.split()):
                    best_match = query
                    break

            if best_match:
                logger.info(f"Found matching query for visualization: '{best_match}'")
                viz_request = VisualizationRequest(
                    user_query=best_match,
                    session_id=request.session_id
                )
                viz_response = await generate_visualization(viz_request)

                if viz_response.success:
                    viz_steps = viz_response.visualizations or []
                    steps_info = "\n".join([
                        f"- Step {v['step']}: {v['description']}"
                        for v in viz_steps
                    ])
                    response_text = (
                        f"I've generated visualizations for '{best_match}'.\n\n"
                        f"The plan has {len(viz_steps)} steps:\n{steps_info}\n\n"
                        f"You can view the detailed visualizations in the Visualization tab."
                    )
                else:
                    response_text = f"I couldn't generate visualizations: {viz_response.error}"

                chat_response = ChatResponse(
                    response=response_text,
                    timestamp=timestamp,
                    session_id=request.session_id,
                    visualization_data=viz_response.dict() if viz_response.success else None
                )
                save_to_chat_history(request.session_id, chat_response)
                return chat_response
            else:
                chat_response = ChatResponse(
                    response=(
                        "I understand you're asking about visualizations, but I couldn't find "
                        "a matching query in our plan. Could you try rephrasing or providing more details?"
                    ),
                    timestamp=timestamp,
                    session_id=request.session_id
                )
                save_to_chat_history(request.session_id, chat_response)
                return chat_response

        # Otherwise, treat it as a GraphQL query
        else:
            logger.info(f"Processing as GraphQL query: '{message[:50]}...'")
            # First check if we have this query cached
            logger.info(f"Checking cache for GraphQL query: {request.message}")
            #graphql_query, variables, schema_file, schema_content = cache_agent.get_query(request.message)
            graphql_query, variables, schema_content = cache_agent.get_query(request.message)
            extracted_vars = {}  # Initialize extracted_vars here

            if graphql_query:
                logger.info(f"Found cached GraphQL query for: '{message[:50]}...'")

                # Execute the cached query
                exe_req = QueryExecuteRequest(
                    message=request.message,
                    graphql_query=graphql_query,
                    session_id=request.session_id,
                    variables=variables or {},
                    context=request.context
                )
                exe_resp = await execute_graphql_query(exe_req)

                if exe_resp.success and exe_resp.data:
                    # Convert results to CSV using existing function from dataviz_agent
                    csv_string, row_count = convert_json_to_csv_string(exe_resp.data)
                    
                    # Generate a report and title for cached queries
                    # This is the key addition - even for cached queries, we generate a report
                    try:
                        schema_content = schema_content or ""

                        generated_report, generated_title = await react_query_agent.generate_report(
                            graphql_query,
                            exe_resp.data,
                            request.message
                        )

                        query_data = exe_resp.dict()
                        query_data["graphql_query"] = graphql_query

                        if generated_report:
                            response_text = generated_report
                            logger.info(f"Generated report for cached query")
                            query_data["react_report"] = generated_report
                            query_data["title"] = generated_title
                        else:
                            # Fallback to standard response
                            response_text = (
                                f"I found a matching query in the cache and executed it successfully.\n\n"
                                f"The results contain {row_count} rows of data which I've converted to CSV format."
                            )

                        logger.info(f"Successfully executed cached query with {row_count} rows of results")
                    except Exception as e:
                        logger.error(f"Error generating report for cached query: {e}")
                        # Fallback to standard response
                        response_text = (
                            f"I found a matching query in the cache and executed it successfully.\n\n"
                            f"The results contain {row_count} rows of data which I've converted to CSV format."
                        )

                        query_data = exe_resp.dict()
                        query_data["graphql_query"] = graphql_query
                else:
                    # If execution fails, fall back to generating a new query
                    logger.info(f"Cached query execution failed with error: {exe_resp.error}")
                    graphql_query = None
                    # Initialize query_data for this path
                    query_data = exe_resp.dict()
                    query_data["graphql_query"] = None

            # If no cache hit or cached query execution failed, generate a new query
            if not graphql_query:
                logger.info(f"No cache hit or cache execution failed, proceeding to generate new GraphQL query")

                # 1) First try with react_generate
                logger.info(f"=== REACT_GENERATE START ===")
                logger.info(f"Attempting to generate GraphQL using react_generate endpoint")
                react_start_time = datetime.now()

                react_gen_resp = await react_generate_graphql_query(QueryGenerateRequest(
                    message=request.message,
                    session_id=request.session_id,
                    context=request.context,
                    variables={}
                ))

                react_end_time = datetime.now()
                react_duration = (react_end_time - react_start_time).total_seconds()

                # Check if react_generate was successful
                if react_gen_resp.success and react_gen_resp.final_graphql:
                    logger.info(f"=== REACT_GENERATE SUCCESS === (took {react_duration:.2f} seconds)")
                    logger.info(f"Successfully generated GraphQL using react_generate endpoint")
                    logger.info(f"Generated query: {react_gen_resp.final_graphql[:200]}...")
                    #graphql_query = react_gen_resp.final_graphql
                    graphql_query, variables_from_query = clean_graphql_query(react_gen_resp.final_graphql, remove_variables=True)
                    #schema_file = react_gen_resp.schema_file
                    schema_content = react_gen_resp.schema_content
                    if variables_from_query:
                        extracted_vars = variables_from_query
                        logger.info(f"Using variables extracted from query: {variables_from_query}")
                    else:
                        extracted_vars = {}  # ReAct response doesn't include extracted_vars, so initialize empty
                        logger.info("No variables extracted from query")
                else:
                    # Fall back to original generate if react_generate fails
                    logger.info(f"=== REACT_GENERATE FAILED === (took {react_duration:.2f} seconds)")
                    logger.info(f"react_generate failed with error: {react_gen_resp.error}")
                    logger.info(f"Falling back to original generate endpoint")

                    standard_start_time = datetime.now()
                    gen_resp = await generate_graphql_query(QueryGenerateRequest(
                        message=request.message,
                        session_id=request.session_id,
                        context=request.context,
                        variables={}
                    ))
                    standard_end_time = datetime.now()
                    standard_duration = (standard_end_time - standard_start_time).total_seconds()

                    if not gen_resp.success:
                        logger.error(f"Standard generation failed with error: {gen_resp.error}")
                        response_text = f"Failed to generate GraphQL from your message: {gen_resp.error}"
                        chat_response = ChatResponse(
                            response=response_text,
                            timestamp=timestamp,
                            session_id=request.session_id
                        )
                        save_to_chat_history(request.session_id, chat_response)
                        return chat_response

                    logger.info(f"Standard generation succeeded (took {standard_duration:.2f} seconds)")
                    logger.info(f"Generated query: {gen_resp.final_graphql[:200]}...")
                    #graphql_query = gen_resp.final_graphql
                    graphql_query, variables_from_query = clean_graphql_query(gen_resp.final_graphql, remove_variables=True)
                    #schema_file = gen_resp.schema_file
                    schema_content = gen_resp.schema_content
                    if variables_from_query:
                        extracted_vars = variables_from_query
                        logger.info(f"Using variables extracted from query: {variables_from_query}")
                    else:
                        extracted_vars = gen_resp.extracted_vars or {}
                        logger.info(f"Using variables from response: {extracted_vars}")

                # 2) Execute
                logger.info(f"Executing generated GraphQL query")
                exe_req = QueryExecuteRequest(
                    message=request.message,
                    graphql_query=graphql_query,
                    session_id=request.session_id,
                    variables=extracted_vars if 'extracted_vars' in locals() else {},
                    context=request.context
                )
                exe_resp = await execute_graphql_query(exe_req)

                # Initialize query_data based on exe_resp
                query_data = exe_resp.dict()
                query_data["graphql_query"] = graphql_query

                # 3) Cache the query if execution was successful
                if exe_resp.success and exe_resp.data:
                    logger.info(f"Query execution successful, caching query for future use")
                    cache_agent.cache_query(
                        user_query=request.message,
                        final_graphql=graphql_query,
                        variables=extracted_vars if 'extracted_vars' in locals() else {},
                        #schema_file=schema_file,
                        schema_content=schema_content
                    )
                    logger.info(f"Cached new GraphQL query for: '{message[:50]}...'")
                else:
                    logger.error(f"Query execution failed with error: {exe_resp.error}")

            # Process the execution results
            if exe_resp.success and exe_resp.data:
                # Convert the results to CSV using the existing function
                csv_string, row_count = convert_json_to_csv_string(exe_resp.data)

                # Provide a preview
                data_str = json.dumps(exe_resp.data)
                preview = data_str[:200] + "..." if len(data_str) > 200 else data_str

                if graphql_query and not (query_data and query_data.get("react_report")):  # If we used a cached query
                    response_text = (
                        f"I executed your query using a cached GraphQL query. "
                        f"I've converted the results to CSV format with {row_count} rows of data."
                    )
                elif not graphql_query:
                    # Check if we used react_generate or original generate
                    method_used = "ReAct" if 'react_gen_resp' in locals() and react_gen_resp.success else "standard"
                    response_text = (
                        f"I executed your query successfully using the {method_used} generation method. "
                        f"I've converted the results to CSV format with {row_count} rows of data."
                    )
                    logger.info(f"Successfully executed query using {method_used} method with {row_count} rows of results")
            else:
                #response_text = f"I encountered an error: {exe_resp.error}"
                response_text = f"I encountered an error."
                csv_string = ""  # Ensure empty string for csv_data when there's an error
                logger.error(f"Error in query execution: {exe_resp.error}")

            # Make sure query_data is defined
            if query_data is None:
                query_data = {}
                if 'exe_resp' in locals():
                    query_data = exe_resp.dict()
                query_data["graphql_query"] = graphql_query if 'graphql_query' in locals() else None

            # If we used react_generate, include the report in the response
            if 'react_gen_resp' in locals() and react_gen_resp.success:
                query_data["react_report"] = react_gen_resp.report
                query_data["title"] = react_gen_resp.title

                if react_gen_resp.report:
                    response_text = react_gen_resp.report

                logger.info("Including react_report and title in response")

            chat_response = ChatResponse(
                response=response_text,
                timestamp=timestamp,
                session_id=request.session_id,
                query_data=query_data,
                csv_data=csv_string  # Include CSV data in the response
            )
            save_to_chat_history(request.session_id, chat_response)
            return chat_response

    except Exception as e:
        logger.error(f"Error in chat endpoint: {e}")
        logger.exception("Full exception traceback:")
        chat_response = ChatResponse(
            response=f"I'm sorry, I encountered an error: {str(e)}",
            timestamp=datetime.now().isoformat(),
            session_id=request.session_id,
            error=str(e)
        )
        save_to_chat_history(request.session_id, chat_response)
        return chat_response

# -------------------------------------------------------------------------
# Main entrypoint
# -------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn
    host = os.environ.get("API_HOST", "0.0.0.0")
    port = int(os.environ.get("API_PORT", 8000))

    print(f"Starting Solis Agent API on {host}:{port}")
    uvicorn.run(app, host=host, port=port)

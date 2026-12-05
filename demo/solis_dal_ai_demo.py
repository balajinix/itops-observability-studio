import json
import os
import sys
import logging
import glob
import requests
import re
import pandas as pd
from urllib.parse import urlparse

sys.path.append(os.path.abspath("./agents"))

from llm_agent import LLMAgent
from schema_mapping_agent import GraphQLMappingAgent
from dataviz_agent import process_multiple_jsons, list_json_files
from graphql_query_agent import GraphQLQueryAgent
import streamlit as st

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

st.set_page_config(
    page_title="Solis GraphQL",
    layout="wide",
    initial_sidebar_state="collapsed",
)

st.markdown(
    """
    <style>
    /* Set the overall background color to white */
    .stApp {
        background-color: #FFFFFF;
    }
    /* Override the main block container background */
    .block-container {
        background-color: #FFFFFF;
    }
    /* Optionally, adjust the sidebar background too */
    .css-1d391kg {
        background-color: #FFFFFF;
    }
    </style>
    """,
    unsafe_allow_html=True
)

st.image("logo.png", width=600)

# -----------------------------
# Session State Initialization
# -----------------------------
def init_session_state():
    keys_defaults = {
        "user_query": "",
        "openapi_spec": None,
        "generated_schema": "",
        "service_name": "RITS",
        "selected_model": "ibm/granite-3-2-8b-instruct",
        "max_new_tokens": 12800,
        "selected_prompt_method": "Self Reflection",
        "selected_schema_source": "",
        "source_app": "Instana",
        "target_app": "Turbonomic",
        "mapping_type_matches": "",
        "mapping_field_matches": "",
        "mapping_src_schema": "",
        "mapping_dst_schema": "",
        "mapping_pipeline_done": False,
        "mapping_agent" : None,
        "viz_user_query": "",
        "viz_cache": {},
        "plan_steps": [],
        "accepted_plan": []
    }
    for key, default in keys_defaults.items():
        if key not in st.session_state:
            st.session_state[key] = default

init_session_state()

# -----------------------------
# Sidebar: Global Settings
# -----------------------------
st.sidebar.header("Global Settings")

selected_model = st.sidebar.radio(
    "Select Model:",
    [
        "ibm/granite-3-2-8b-instruct",
        "ibm/granite-34b-code-instruct",
        "mistralai/mistral-large",
        "meta-llama/llama-3-3-70b-instruct"
    ],
    index=0,
    key="model_radio"
)

selected_prompt_method = st.sidebar.radio(
    "Select Prompt Method:",
    ["Self Reflection", "ReAct", "Few Shot"],
    index=0,
    key="prompt_radio"
)

if st.sidebar.button("Update Settings", key="submit_settings"):
    st.session_state["selected_model"] = selected_model
    st.session_state["selected_prompt_method"] = selected_prompt_method
    st.sidebar.success("Settings updated!")

DOMAIN_TOKENS = {
    "poc-turbonomic.instana.io": "POC_API_TOKEN"
}

def get_token_for_domain(domain: str) -> str:
    """
    Retrieve the correct token from environment variables, based on the domain -> env var map.
    """
    # e.g. domain = "ibmdemo-instanaibm.instana.io"
    env_var = DOMAIN_TOKENS.get(domain, "")
    if not env_var:
        raise ValueError(f"No environment variable mapping found for domain: {domain}")
    token = os.getenv(env_var)
    if not token:
        raise ValueError(f"Environment variable {env_var} not set or empty.")
    return token

@st.cache_data
def load_plan_json(plan_path="./data/graphql/plan.json"):
    if os.path.exists(plan_path):
        with open(plan_path, "r", encoding="utf-8") as f:
            return json.load(f)
    else:
        st.warning(f"Plan file not found at {plan_path}. Returning empty.")
        return {}

def find_plan_for_query(user_query: str, plan_data: dict) -> list:
    """
    A simple direct match: if user_query is in plan_data keys, return that plan steps list.
    """
    if user_query in plan_data:
        return plan_data[user_query]
    return []

def load_plan_execution_cache(cache_path="./data/cache/plan_execution_cache.json") -> dict:
    if os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def execute_plan_and_save_json(plan_steps, output_dir="./data/dataviz"):
    """
    For each step in plan_steps, if it's a GET or POST, execute the request and store the JSON result as
    step_<i>.json in output_dir. If the file already exists, skip the request and return the file path.
    Return a list of the JSON file paths.
    """
    os.makedirs(output_dir, exist_ok=True)
    json_paths = []

    for idx, step in enumerate(plan_steps, start=1):
        # Determine the output file path for this step.
        out_path = os.path.join(output_dir, f"step_{idx}.json")
        
        # If the file exists, use it and skip execution.
        if os.path.exists(out_path):
            logger.info(f"File already exists for step {idx}: {out_path}. Skipping execution.")
            json_paths.append(out_path)
            continue

        rest_example = step.get("rest_example", "")
        if not rest_example:
            continue
        parts = rest_example.split(maxsplit=2)
        if len(parts) < 2:
            continue

        method = parts[0].upper()
        url = parts[1]
        parsed = urlparse(url)
        domain = parsed.netloc

        try:
            token = get_token_for_domain(domain)
        except Exception as e:
            logger.info(f"Error retrieving token for domain {domain}: {e}")
            continue

        headers = {
            "Authorization": f"apiToken {token}",
            "Content-Type": "application/json"
        }

        payload = step.get("payload", {})
        try:
            if method == "GET":
                resp = requests.get(url, headers=headers, timeout=10)
            elif method == "POST":
                resp = requests.post(url, headers=headers, json=payload, timeout=10)
            else:
                logger.info(f"Unsupported method {method} in step {idx}")
                continue

            resp.raise_for_status()
            data = resp.json()
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            json_paths.append(out_path)
        except Exception as e:
            st.error(f"Error on step {idx}: {e}")
    return json_paths

def load_viz_cache(cache_path="./data/cache/dataviz_cache.json"):
    """Load the visualization cache from a JSON file. Return an empty dict if not found."""
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cache = json.load(f)
                logger.info(f"Loaded visualization cache from {cache_path}")
                return cache
        except Exception as e:
            logger.warn(f"[ERROR] Loading viz cache from {cache_path}: {e}")
    return {}

def save_viz_cache(cache, cache_path="./data/cache/dataviz_cache.json"):
    """Save the visualization cache to a JSON file."""
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=4)
        logger.info(f"Saved visualization cache to {cache_path}")
    except Exception as e:
        logger.warn(f"[ERROR] Saving viz cache to {cache_path}: {e}")


def sanitize_query_for_dirname(user_query, max_words=5):
    """
    Convert user_query into a safe directory name:
      1) Split by whitespace
      2) Take first 'max_words' words
      3) Remove punctuation & convert to lowercase
      4) Join with underscores
    Returns a string like: "tell_me_which_active"
    """
    words = user_query.strip().split()
    words = words[:max_words]  # keep only first N words
    cleaned_words = []
    for w in words:
        # remove punctuation from each word (anything not alphanumeric, underscore, or hyphen)
        # and make it lower
        w_clean = re.sub(r'[^\w-]', '', w).lower()
        if w_clean:
            cleaned_words.append(w_clean)
    if not cleaned_words:
        return "unnamed"
    return "_".join(cleaned_words)


tabs = st.tabs(["Querying", "Mapping", "Log Pruning", "Visualization"])

# ---------------------------
# TAB 1: Querying
# ---------------------------
with tabs[0]:
    st.subheader("GraphQL Querying")
    st.write("Select a query from the dropdown below or type your own query.")

    # Load plan data and extract keys as available queries
    plan_data = load_plan_json()
    queries_list = list(plan_data.keys())
    if queries_list:
        selected_query = st.selectbox("Select Query", queries_list, key="query_select")
        st.session_state.graphql_query = selected_query
    else:
        st.warning("No queries found in plan.json.")

    # Allow the user to type a custom query as well
    custom_query = st.text_area("Or type your own query", value="", height=100, key="custom_query")
    if custom_query.strip():
        st.session_state.graphql_query = custom_query.strip()

    # Add a section for variables
    st.subheader("Query Variables (Optional)")
    variables_json = st.text_area(
        "Enter variables in JSON format", 
        value='{}', 
        height=100,
        help="Enter GraphQL variables in JSON format, e.g., {\"limit\": 10, \"name\": \"test\"}"
    )
    
    # Parse variables JSON
    try:
        variables = json.loads(variables_json) if variables_json.strip() else {}
    except json.JSONDecodeError:
        st.error("Invalid JSON in variables field. Please check your syntax.")
        variables = {}

    # Button row with Generate and Reset options
    col1, col2 = st.columns([1, 4])
    with col1:
        if st.button("Generate Query", key="generate_query_btn"):
            st.session_state["show_query_results"] = True

    with col2:
        if "show_query_results" in st.session_state and st.session_state["show_query_results"]:
            if st.button("Reset", key="reset_query_btn"):
                st.session_state["show_query_results"] = False
                st.rerun()

    # Check if we should show and process the query
    if "show_query_results" in st.session_state and st.session_state["show_query_results"]:
        # Retrieve the user query
        user_query = st.session_state.get("graphql_query", "").strip()
        if not user_query:
            st.error("No query provided. Please type or select a query first.")
        else:
            st.markdown(f"**User Query:** {user_query}")

            from dotenv import load_dotenv
            load_dotenv()
            auth_token = os.environ.get("GRAPHQL_AUTH_TOKEN")
            
            if not auth_token:
                st.error("Authentication token not found in .env file. Please add GRAPHQL_AUTH_TOKEN to your .env file.")
            else:
                if "query_agent" not in st.session_state or st.session_state["query_agent"] is None:
                    st.session_state["query_agent"] = GraphQLQueryAgent(
                        base_schema_dir="./data/graphql",
                        service_name=st.session_state["service_name"],
                        model_name=st.session_state["selected_model"],
                        graphql_endpoint="https://watzen.us-east-a.ibm.stepzen.net/solis-dal/federated-all/graphql",
                        results_dir="./data/results",
                        auth_token=auth_token
                    )
                query_agent = st.session_state["query_agent"]

                # (1) Find relevant schema for the query.
                st.info("Finding relevant schema...")
                chosen_key, chosen_content = query_agent.find_relevant_schema(user_query)
                if not chosen_content:
                    st.error("No relevant schema found.")
                else:
                    st.markdown("### Relevant Schema")
                    st.markdown(f"**Schema File:** {chosen_key}")
                    # Display the schema in a text area with a fixed height and vertical scroll.
                    st.text_area("", value=chosen_content, height=600, key="schema_display")
                    
                    schema_details = {"db_id": chosen_key, "schema_content": chosen_content}

                    # (2) Build the prompt.
                    st.info("Building prompt...")
                    prompt = query_agent.build_prompt(user_query, schema_details, "DemoDataset")
                    st.markdown("### Prompt Built")
                    st.text_area("Editable Prompt", value=prompt, height=300, key="prompt_edit")

                    # (3) Generate GraphQL query.
                    st.info("Generating GraphQL query...")
                    partial_graphql = query_agent.generate_graphql(prompt)
                    
                    # (4) Extract query and variables from LLM response.
                    st.info("Extracting query and variables...")
                    query_text, extracted_vars = query_agent.extract_query_and_variables(partial_graphql)
                    
                    # Remove "graphql query: " prefix if it exists
                    if query_text.lower().startswith("graphql query:"):
                        query_text = query_text[len("graphql query:"):].strip()
                    
                    # Merge user-provided variables with extracted variables (user vars take precedence)
                    merged_variables = {}
                    if extracted_vars:
                        merged_variables.update(extracted_vars)
                        st.markdown("### Extracted Variables")
                        st.json(extracted_vars)
                    if variables:
                        merged_variables.update(variables)
                    
                    # (5) Fill in any placeholders.
                    st.info("Filling placeholders (if any)...")
                    final_graphql = query_agent.slot_fill_arguments(query_text, {})
                    
                    # (6) Self-reflect on the query.
                    st.info("Self-reflecting on the query...")
                    final_graphql = query_agent.self_reflect_before_execution(final_graphql)
                    
                    # Display the final query and variables only once in an editable text area.
                    st.markdown("### Final GraphQL Query")
                    edited_query = st.text_area(
                        "Edit the generated query before execution",
                        value=final_graphql,
                        height=300,
                        key="edited_query"
                    )
                    
                    st.markdown("### Final Query Variables")
                    edited_variables_json = st.text_area(
                        "Edit the variables before execution",
                        value=json.dumps(merged_variables, indent=2),
                        height=300,
                        key="edited_variables"
                    )
                    try:
                        merged_variables = json.loads(edited_variables_json) if edited_variables_json.strip() else {}
                    except json.JSONDecodeError:
                        st.error("Invalid JSON in edited variables. Using original variables instead.")
                    
                    # Use the edited query instead of the generated one
                    final_graphql = edited_query

                    # Store the final GraphQL query and variables in session state for execution
                    st.session_state["final_graphql"] = final_graphql
                    st.session_state["variables"] = merged_variables
                    st.session_state["schema_details"] = {"key": chosen_key, "content": chosen_content}

                    # Execute query automatically
                    st.info("Executing GraphQL query...")
                    result = query_agent.execute_query(
                        user_query, 
                        final_graphql, 
                        user_context={},
                        variables=merged_variables
                    )
                    
                    if result.get("error"):
                        st.error(f"Error executing query: {result['error']}")
                        st.info("Attempting self-reflection on error...")
                        revised_query = query_agent.self_reflect_on_error(final_graphql, result["error"])
                        
                        if revised_query.strip() != final_graphql.strip():
                            st.info("Executing revised query...")
                            second_result = query_agent.execute_query(
                                user_query,
                                revised_query,
                                user_context={},
                                variables=merged_variables
                            )
                            
                            if not second_result.get("error"):
                                result = second_result
                                final_graphql = revised_query
                                
                    st.markdown("### Query Result")
                    st.json(result)
                    
                    # Add "Execute Query" button at the end for re-running with modifications
                    if st.button("Re-execute Query", key="execute_query_btn"):
                        st.info("Re-executing GraphQL query with current edits...")
                        result = query_agent.execute_query(
                            user_query, 
                            final_graphql, 
                            user_context={},
                            variables=merged_variables
                        )
                        
                        if result.get("error"):
                            st.error(f"Error executing query: {result['error']}")
                        else:
                            st.success("Query executed successfully!")
                            st.markdown("### Updated Query Result")
                            st.json(result)

                    # Save run info in history (initialize if not present)
                    if "query_run_history" not in st.session_state:
                        st.session_state["query_run_history"] = []

                    run_data = {
                        "user_question": user_query,
                        "schema_file": chosen_key,
                        "schema_content": chosen_content,
                        "final_graphql": final_graphql,
                        "variables": merged_variables,
                        "result": result
                    }
                    st.session_state["query_run_history"].append(run_data)

# ---------------------------
# TAB 2: GraphQL Mapping
# ---------------------------
with tabs[1]:
    st.subheader("GraphQL Mapping")

    # Load or create the mapping agent
    if "mapping_agent" not in st.session_state or st.session_state["mapping_agent"] is None:
        st.session_state["mapping_agent"] = GraphQLMappingAgent(base_schema_dir="./data/graphql")

    mapping_agent = st.session_state["mapping_agent"]

    # Create inner tabs for mapping via text input vs. via checklist.
    mapping_inner_tabs = st.tabs(["Mapping: Text Input", "Mapping: Checklist Selection"])

    # --------- Mapping: Text Input Tab ---------
    with mapping_inner_tabs[0]:
        st.subheader("Mapping: Text Input")
        st.info("Enter a mapping command such as: \n\n`Map concert vulnerabilities to turbo entities`")
        mapping_command = st.text_area("Mapping Command", value="", height=100, key="mapping_command_text")
        if st.button("Submit Mapping Command", key="submit_mapping_command"):
            try:
                with st.spinner("Running mapping..."):
                    result, source_name, target_name = mapping_agent.run_agent(mapping_command)
                    st.session_state["mappings_result"] = result
                    st.success(f"Mapping complete between {source_name} and {target_name}!")
                    st.json(result)
            except Exception as e:
                st.error(f"Mapping failed: {str(e)}")
                        

    # --------- Mapping: Checklist Selection Tab ---------
    with mapping_inner_tabs[1]:
        st.subheader("Mapping: Checklist Selection")
        # # Ensure sets exist for the candidate endpoints.
        if "instana_db_selections" not in st.session_state:
            st.session_state["instana_db_selections"] = set()
        if "turbo_db_selections" not in st.session_state:
            st.session_state["turbo_db_selections"] = set()
        if "concert_db_selections" not in st.session_state:
            st.session_state["concert_db_selections"] = set()
        if "solis_db_selections" not in st.session_state:
            st.session_state["solis_db_selections"] = set()

        # # Gather endpoints from mapping_agent data:
        instana_endpoints = [x.replace("Instana/", "").replace(".graphql", "") for x in mapping_agent.schema_map.keys() if "Instana" in x]
        turbo_endpoints = [x.replace("Turbo/", "").replace(".graphql", "") for x in mapping_agent.schema_map.keys() if "Turbo" in x]
        concert_endpoints = [x.replace("Concert/", "").replace(".graphql", "") for x in mapping_agent.schema_map.keys() if "Concert" in x]

        col_instana, col_turbo, col_concert, col_solis = st.columns(4)

        with col_instana:
            st.write("### Instana Types")
            updated_instana = set()
            for ep in instana_endpoints:
                if st.checkbox(ep, value=(ep in st.session_state["instana_db_selections"]), key=f"instana_{ep}"):
                    updated_instana.add(ep)
            st.session_state["instana_db_selections"] = updated_instana

        with col_turbo:
            st.write("### Turbonomic Types")
            updated_turbo = set()
            for ep in turbo_endpoints:
                if st.checkbox(ep, value=(ep in st.session_state["turbo_db_selections"]), key=f"turbo_{ep}"):
                    updated_turbo.add(ep)
            st.session_state["turbo_db_selections"] = updated_turbo

        with col_concert:
            st.write("### Concert Types")
            updated_concert = set()
            for ep in concert_endpoints:
                if st.checkbox(ep, value=(ep in st.session_state["concert_db_selections"]), key=f"concert_{ep}"):
                    updated_concert.add(ep)
            st.session_state["concert_db_selections"] = updated_concert

        st.write("**Selections**:")
        st.json({
            "Instana": list(st.session_state["instana_db_selections"]),
            "Turbonomic": list(st.session_state["turbo_db_selections"]),
            "Concert": list(st.session_state["concert_db_selections"]),
        })

        # 5) Let user pick which app is the source, which is the target
        possible_apps = ["Instana", "Turbonomic", "Concert"]
        st.session_state["source_app"] = st.selectbox("Pick Source App", possible_apps, index=0)
        st.session_state["target_app"] = st.selectbox("Pick Target App", [a for a in possible_apps if a != st.session_state["source_app"]], index=0)

        if st.button("Generate Mapping via Checklist", key="gen_mapping_checklist_btn"):
            #find the source app & db 
            src_app = st.session_state["source_app"]
            if src_app == "Instana":
                for ep in st.session_state["instana_db_selections"]:
                    src_db = ep
            elif src_app == "Turbonomic":
                for ep in st.session_state["turbo_db_selections"]:
                    src_db = ep
            elif src_app == "Concert":
                for ep in st.session_state["concert_db_selections"]:
                    src_db = ep
            else:
                st.error(f"{src_app} does not exist")

            # Find the target app & db
            tgt_app = st.session_state["target_app"]
            if tgt_app == "Instana":
                for ep in st.session_state["instana_db_selections"]:
                    tgt_db = ep
            elif tgt_app == "Turbonomic":
                for ep in st.session_state["turbo_db_selections"]:
                    tgt_db = ep
            elif tgt_app == "Concert":
                for ep in st.session_state["concert_db_selections"]:
                    tgt_db = ep
            else:
                st.error(f"{tgt_app} does not exist")
            
            print(src_app + src_db, tgt_app + tgt_db)
            
            #create the mapping command
            mapping_command = f"map {src_app} {src_db} to {tgt_app} {tgt_db}"
            try:
                with st.spinner("Running mapping..."):
                    result, source_name, target_name = mapping_agent.run_agent(mapping_command)
                    st.session_state["mappings_result"] = result
                    st.success(f"Mapping complete between {source_name} and {target_name}!")
                    st.json(result)
            except Exception as e:
                st.error(f"Mapping failed: {str(e)}")



# ---------------------------
# TAB 3: Log Pruning 
# ---------------------------
with tabs[2]:
    st.subheader("Log Pruning")

# ---------------------------
# TAB 4: Visualization
# ---------------------------
with tabs[3]:
    st.subheader("Visualization")

    # Load the plan data and extract the list of queries
    plan_data = load_plan_json()
    user_queries_list = list(plan_data.keys())

    if user_queries_list:
        # Use a dropdown (selectbox) to choose a visualization query
        selected_query = st.selectbox("Select Visualization Query", user_queries_list, key="viz_query_select")
        st.session_state.viz_user_query = selected_query
    else:
        st.warning("No queries found in plan.json.")

    # Button row with Visualize and Reset options
    col1, col2 = st.columns([1, 4])
    with col1:
        if st.button("Visualize", key="visualize_btn"):
            st.session_state["show_visualization"] = True

    with col2:
        if "show_visualization" in st.session_state and st.session_state["show_visualization"]:
            if st.button("Reset", key="reset_viz_btn"):
                st.session_state["show_visualization"] = False
                st.rerun()

    # Check if we should show and process the visualization
    if "show_visualization" in st.session_state and st.session_state["show_visualization"]:
        user_query = st.session_state.get("viz_user_query", "").strip()
        if not user_query:
            st.warning("No query found. Please select a query above.")
        else:
            st.markdown(f"**User Query**: {user_query}")

            msg_placeholder = st.empty()
            msg_placeholder.info("Loading visualization cache...")

            cache_file = "./data/cache/dataviz_cache.json"

            if "viz_cache" not in st.session_state:
                st.session_state["viz_cache"] = load_viz_cache(cache_file)
            msg_placeholder.info("Visualization cache loaded.")

            cache_info = st.session_state["viz_cache"].get(user_query, {})

            msg_placeholder.info("Loading plan data...")
            plan_data = load_plan_json()
            plan_steps = find_plan_for_query(user_query, plan_data)
            if not plan_steps:
                st.error(f"No plan steps found for '{user_query}' in plan.json.")
            else:
                # Use the sanitized user query as the directory name
                query_dir_part = sanitize_query_for_dirname(user_query, max_words=5)
                base_dir = f"./data/dataviz/{query_dir_part}"

                # If images already cached, just show them
                if "images_dir" in cache_info and os.path.isdir(cache_info["images_dir"]):
                    msg_placeholder.success("Using cached images for this query. Disable cache to regenerate each time.")
                    images_dir = cache_info["images_dir"]
                    for idx, step in enumerate(plan_steps, start=1):
                        description = step.get("description", f"Step {idx}")
                        csv_file = os.path.join(images_dir, f"step_{idx}.csv")
                        if os.path.exists(csv_file):
                            st.markdown(f"### Step {idx}: {description}")
                            try:
                                st.markdown("**CSV Preview:**")
                                df = pd.read_csv(csv_file)
                                st.dataframe(df, height=400)
                            except Exception as e:
                                continue
                        else:
                            continue
                        image_files = sorted(glob.glob(os.path.join(images_dir, f"step_{idx}_*.png")))
                        if image_files:
                            st.markdown("**Visualizations:**")
                            for img in image_files:
                                st.image(img, caption=os.path.basename(img))
                        else:
                            st.warning(f"No images found for step {idx}.")
                        st.markdown("---")
                    msg_placeholder.empty()

                else:
                    # Otherwise, check JSON results or generate them
                    if "json_dir" in cache_info and os.path.isdir(cache_info["json_dir"]):
                        msg_placeholder.success(f"Using cached JSON results. Disable cache to regenerate each time.")
                        json_dir = cache_info["json_dir"]
                    else:
                        msg_placeholder.info("Executing plan steps to generate JSON results...")
                        os.makedirs(base_dir, exist_ok=True)
                        json_dir = os.path.join(base_dir, "json")
                        os.makedirs(json_dir, exist_ok=True)

                        json_files = execute_plan_and_save_json(plan_steps, output_dir=json_dir)
                        if not json_files:
                            st.error("No JSON files generated (maybe all steps were GET/POST failures?).")
                        else:
                            cache_info["json_dir"] = json_dir
                            st.session_state["viz_cache"][user_query] = cache_info
                            msg_placeholder.success("JSON results generated and cached.")

                            # Generate images + CSV from JSON
                            msg_placeholder.info("Generating images with dataviz agent...")

                            images_dir = os.path.join(base_dir, "images")
                            os.makedirs(images_dir, exist_ok=True)

                            try:
                                process_multiple_jsons(
                                    json_files=list_json_files(json_dir, recursive=False),
                                    csv_files_dir=images_dir,
                                    output_dir=images_dir,
                                    user_query=user_query
                                )
                                msg_placeholder.success(f"Visualizations created in: {images_dir}")
                                cache_info["images_dir"] = images_dir
                                st.session_state["viz_cache"][user_query] = cache_info
                                save_viz_cache(st.session_state["viz_cache"], cache_file)

                                # Now, display step-by-step:
                                for idx, step in enumerate(plan_steps, start=1):
                                    description = step.get("description", f"Step {idx}")
                                    # CSV file for the step
                                    csv_file = os.path.join(images_dir, f"step_{idx}.csv")
                                    if os.path.exists(csv_file):
                                        st.markdown(f"### Step {idx}: {description}")
                                        try:
                                            st.markdown("**CSV Preview:**")
                                            df = pd.read_csv(csv_file)
                                            st.dataframe(df, height=400)
                                        except Exception as e:
                                            continue
                                    else:
                                        continue

                                    # Display images corresponding to the step
                                    image_files = sorted(glob.glob(os.path.join(images_dir, f"step_{idx}_*.png")))
                                    if image_files:
                                        st.markdown("**Visualizations:**")
                                        for img in image_files:
                                            st.image(img, caption=os.path.basename(img))
                                    else:
                                        st.warning(f"No images found for step {idx}.")

                                    st.markdown("---")
                                msg_placeholder.empty()

                            except Exception as e:
                                st.error(f"Error creating visualizations: {e}")

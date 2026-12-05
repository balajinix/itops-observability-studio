# helper.py
import os
import re
import json
import logging

logger = logging.getLogger(__name__)

def sanitize_query_for_dirname(query_str: str, max_words: int = 8) -> str:
    """
    Turn a user query into a short, filename-friendly string.
    E.g. "Show me the pods with cpu>80" => "show_me_the_pods_with_cpu80"
    """
    words = re.findall(r"[a-zA-Z0-9]+", query_str.lower())
    words = words[:max_words]
    return "_".join(words)

def load_plan_json(plan_file: str = "data/graphql/plan.json") -> dict:
    """
    Load the plan.json file that contains query plans.
    """
    if not os.path.exists(plan_file):
        logger.warning(f"Plan file not found: {plan_file}")
        return {}
    try:
        with open(plan_file, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.error(f"Error loading plan file: {e}")
        return {}

def find_plan_for_query(user_query: str, plan_data: dict) -> list:
    """
    Find the plan steps for a specific query in the plan data.
    """
    if user_query in plan_data:
        return plan_data[user_query]
    return []

def load_viz_cache(cache_file: str) -> dict:
    """
    Load the visualization cache file.
    """
    if os.path.exists(cache_file):
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error loading viz cache: {e}")
    return {}

def save_viz_cache(cache_data: dict, cache_file: str):
    """
    Save the visualization cache to file.
    """
    os.makedirs(os.path.dirname(cache_file), exist_ok=True)
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump(cache_data, f, indent=2)
    except Exception as e:
        logger.error(f"Error saving viz cache: {e}")

def execute_plan_and_save_json(plan_steps: list, output_dir: str) -> list:
    """
    Execute the plan steps and save the results as JSON files.
    This would need to be adapted based on your actual implementation.
    For now, just return an empty list as a placeholder.
    """
    # Implementation depends on how your Streamlit or other app executes plans
    json_files = []
    return json_files


def clean_graphql_query(graphql_query: str, remove_variables: bool = True) -> tuple:
    """
    Clean and format a GraphQL query to ensure it's properly formatted for execution.
    
    This function:
    1. Removes markdown formatting
    2. Strips prefixes like "graphql" or "GraphQL Query:"
    3. Ensures the query starts with "query" or "mutation"
    4. Removes invalid trailing commas between fields
    5. Separates variables from the query if present
    
    Args:
        graphql_query: The raw GraphQL query string to clean
        remove_variables: If True, extract and return variables separately from the query
        
    Returns:
        A tuple of (cleaned_query, variables_dict) where variables_dict may be None
    """
    if not graphql_query:
        return graphql_query, None
    
    variables_dict = None
    
    # Check if there's a Variables section after the query
    variables_match = re.search(r'```\s*\n\s*Variables\s*\(JSON\s*format\):\s*```\s*\n', graphql_query, re.IGNORECASE)
    if variables_match and remove_variables:
        # Split into query and variables parts
        variables_start = variables_match.start()
        query_part = graphql_query[:variables_start].strip()
        variables_part = graphql_query[variables_start:].strip()
        
        # Extract variables JSON
        try:
            # Find the JSON content
            json_match = re.search(r'```\s*\n\s*(\{.*?\})\s*', variables_part, re.DOTALL)
            if json_match:
                variables_json = json_match.group(1)
                # Parse the JSON to extract the variables
                import json
                parsed = json.loads(variables_json)
                if isinstance(parsed, dict):
                    variables_dict = parsed.get("variables", parsed)
        except Exception as e:
            print(f"Error parsing variables JSON: {e}")
        
        # Continue processing with just the query part
        graphql_query = query_part
        
    # Remove markdown code block formatting if present
    if "```" in graphql_query:
        # Find the first code block
        start_idx = graphql_query.find("```")
        if start_idx >= 0:
            # Find the end of the first line with ```
            start_idx = graphql_query.find("\n", start_idx)
            if start_idx >= 0:
                start_idx += 1  # Move past the newline
                
                # Find the end of the code block
                end_idx = graphql_query.find("```", start_idx)
                if end_idx >= 0:
                    # Extract just the content between ``` markers
                    graphql_query = graphql_query[start_idx:end_idx].strip()
    
    # Remove common prefixes
    prefixes = ["graphql ", "graphql query:", "query:"]
    for prefix in prefixes:
        if graphql_query.lower().startswith(prefix):
            graphql_query = graphql_query[len(prefix):].strip()
            break
    
    # Find where "query" or "mutation" starts
    query_start = graphql_query.find("query ")
    mutation_start = graphql_query.find("mutation ")
    
    # If there's text before "query" or "mutation", remove it
    if query_start > 0:
        graphql_query = graphql_query[query_start:]
    elif mutation_start > 0:
        graphql_query = graphql_query[mutation_start:]
    
    # Remove any trailing commas from the fields (not valid in GraphQL)
    graphql_query = re.sub(r',(\s*[})])', r'\1', graphql_query)
    
    return graphql_query.strip(), variables_dict


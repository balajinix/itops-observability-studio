#!/bin/bash

echo "Starting Solis DAL Multi-Agent System..."

# SKIP_UV_SYNC=1 runs the agents from their existing venvs without syncing them first.
# Useful when the venvs were built ahead of time.
if [ -n "$SKIP_UV_SYNC" ]; then
    export UV_NO_SYNC=1 UV_FROZEN=1
fi

mkdir -p logs

echo "Cleaning up previous log files..."
rm -f logs/*.log logs/*.pid

GRAPHQL_DIR="graphql_query_agent"
SCHEMA_DIR="schema_mapping_agent"
DASHBOARD_DIR="dashboard_agent"
TRACE_PRUNING_DIR="trace_pruning_agent"
NARRATION_DIR="narration_agent"
HOST_DIR="a2a_host_agent"
ORCHESTRATOR_DIR="orchestrator"

run_with_venv() {
    local dir=$1
    local cmd=$2
    local log_file=$3
    local pid_file=$4
    
    echo "Starting in $dir..."
    
    # Store original directory
    local original_dir=$(pwd)
    
    # Check if directory exists before changing to it
    if [ ! -d "$dir" ]; then
        echo "Error: Directory $dir not found"
        echo "Current working directory: $(pwd)"
        echo "Available directories: $(ls -la | grep ^d)"
        return 1
    fi
    
    cd "$dir"
    
    # Check if venv exists
    if [ ! -d ".venv" ]; then
        echo "Error: .venv not found in $dir"
        echo "Please run 'uv venv' and 'uv sync --no-editable --link-mode=copy' in $dir first"
        # Return to original directory
        cd "$original_dir"
        return 1
    fi
    
    # Deactivate any existing venv first
    if [ ! -z "$VIRTUAL_ENV" ]; then
        deactivate 2>/dev/null || true
        unset VIRTUAL_ENV
    fi
    
    # Sync dependencies without editable install
    echo "Syncing dependencies in $dir..."
    source .venv/bin/activate
    [ -n "$SKIP_UV_SYNC" ] || uv sync --no-editable --link-mode=copy

    
    # Run command
    nohup $cmd > "$original_dir/$log_file" 2>&1 &
    local pid=$!
    echo $pid > "$original_dir/$pid_file"
    echo "Started with PID: $pid"
    
    # Deactivate to clean up for next agent
    deactivate 2>/dev/null || true
    unset VIRTUAL_ENV
    
    cd "$original_dir"
    return 0
}



echo "=== Starting Solis GraphQL Server (Apollo) ==="
# Replaces the deprecated StepZen endpoint. NODE_BIN can point at a Node >= 20 install.
GRAPHQL_SERVER_DIR="graphql_server"
GRAPHQL_PORT=${GRAPHQL_PORT:-4000}
NODE_BIN=${NODE_BIN:-node}
if [ -f "$GRAPHQL_SERVER_DIR/schema/solis.graphql" ] && [ -d "$GRAPHQL_SERVER_DIR/node_modules" ]; then
    (cd "$GRAPHQL_SERVER_DIR" && PORT=$GRAPHQL_PORT exec nohup "$NODE_BIN" src/server.mjs < /dev/null > ../logs/graphql_server.log 2>&1) &
    GRAPHQL_SERVER_PID=$!
    echo $GRAPHQL_SERVER_PID > logs/graphql_server.pid
    echo "Started Solis GraphQL server with PID: $GRAPHQL_SERVER_PID (Port: $GRAPHQL_PORT)"
else
    GRAPHQL_SERVER_PID="failed"
    echo "Warning: $GRAPHQL_SERVER_DIR is not built (run npm ci && npm run build there); GraphQL queries will fail"
fi

echo "=== Starting Main Agents ==="

echo "Starting GraphQL Query Agent..."
if ! run_with_venv "$GRAPHQL_DIR" "uv run --active app/__main__.py" "logs/graphql_agent.log" "logs/graphql_agent.pid"; then
    exit 1
fi
GRAPHQL_PID=$(cat logs/graphql_agent.pid)

echo "Starting Schema Mapping Agent..."
if ! run_with_venv "$SCHEMA_DIR" "uv run --active app/__main__.py" "logs/schema_agent.log" "logs/schema_agent.pid"; then
    exit 1
fi
SCHEMA_PID=$(cat logs/schema_agent.pid)

echo "Starting Dashboard Visualization Agent..."
if ! run_with_venv "$DASHBOARD_DIR" "uv run --active app/__main__.py" "logs/dashboard_agent.log" "logs/dashboard_agent.pid"; then
    exit 1
fi
DASHBOARD_PID=$(cat logs/dashboard_agent.pid)

echo "Starting Trace Pruning Agent (the data lifecycle agent)..."
if ! run_with_venv "$TRACE_PRUNING_DIR" "uv run --active app/__main__.py" "logs/trace_pruning_agent.log" "logs/trace_pruning_agent.pid"; then
    exit 1
fi
TRACE_PRUNING_PID=$(cat logs/trace_pruning_agent.pid)

echo "Starting Narration Agent (reads a data story aloud with a local voice)..."
# Not routed by the orchestrator: the web UI calls it for its Listen button. It loads the voice
# model at start-up (a few seconds; the weights are downloaded once into the Hugging Face cache).
if ! run_with_venv "$NARRATION_DIR" "python -m app --port 8005" "logs/narration_agent.log" "logs/narration_agent.pid"; then
    echo "Warning: the narration agent did not start; the Listen button will report an error"
    NARRATION_PID="failed"
else
    NARRATION_PID=$(cat logs/narration_agent.pid)
fi

echo "Waiting for LangGraph agents to initialize..."
sleep 5

echo "Starting Host Agent Orchestrator..."
cd "$HOST_DIR"

if [ ! -d ".venv" ]; then
    echo "Error: .venv not found in $HOST_DIR"
    echo "Please run 'uv venv' and 'uv sync --no-editable --link-mode=copy' in $HOST_DIR first"
    exit 1
fi

if [ ! -z "$VIRTUAL_ENV" ]; then
    deactivate 2>/dev/null || true
    unset VIRTUAL_ENV
fi

source .venv/bin/activate
echo "Syncing dependencies in $HOST_DIR..."
[ -n "$SKIP_UV_SYNC" ] || uv sync --no-editable --link-mode=copy

nohup uv run --active adk web --host 0.0.0.0 --port 8080 . > ../logs/a2a_host_agent.log 2>&1 &
ORCHESTRATOR_PID=$!
echo $ORCHESTRATOR_PID > ../logs/a2a_host_agent.pid
echo "Started a2a_host_agent with PID: $ORCHESTRATOR_PID"
cd ..

echo ""
echo "=== Starting the web UI ==="
# The demo's own UI (web/), in front of the orchestrator. It uses the orchestrator's
# environment, which already has FastAPI, uvicorn and httpx.
WEB_PORT=${WEB_PORT:-8090}
ADK_URL=http://127.0.0.1:8080 WEB_PORT=$WEB_PORT nohup "$HOST_DIR/.venv/bin/python" web/server.py < /dev/null > logs/web_ui.log 2>&1 &
WEB_UI_PID=$!
echo $WEB_UI_PID > logs/web_ui.pid
echo "Started the web UI with PID: $WEB_UI_PID (Port: $WEB_PORT)"

echo ""
echo "=== Solis DAL Multi-Agent System Started ==="
echo ""
echo "Main Agents:"
echo "  GraphQL Query Agent:      $GRAPHQL_PID (Port: 8001)"
echo "  Schema Mapping Agent:     $SCHEMA_PID (Port: 8002)"
echo "  Dashboard Visualization:  $DASHBOARD_PID (Port: 8003)"
echo "  Trace Pruning Agent:      $TRACE_PRUNING_PID (Port: 8004)"
echo "  Narration Agent:          $NARRATION_PID (Port: 8005)"
echo "  Host Agent Orchestrator:  $ORCHESTRATOR_PID (Port: 8080)"
echo "  Web UI:                   $WEB_UI_PID (Port: $WEB_PORT)"
echo ""
echo "Agent URLs:"
echo "  GraphQL Query Agent:      http://localhost:8001"
echo "  Schema Mapping Agent:     http://localhost:8002"
echo "  Dashboard Visualization:  http://localhost:8003"
echo "  Trace Pruning Agent:      http://localhost:8004"
echo "  Narration Agent:          http://localhost:8005"
echo "  Web Interface:            http://$(hostname -f):$WEB_PORT/"
echo "  ADK dev UI (debugging):   http://$(hostname -f):8080/dev-ui"
echo ""
echo "GraphQL:"
echo "  Solis GraphQL (Apollo):   $GRAPHQL_SERVER_PID  http://localhost:${GRAPHQL_PORT}/"
echo ""
echo "Monitor logs:"
echo "  tail -f logs/graphql_agent.log"
echo "  tail -f logs/schema_agent.log"
echo "  tail -f logs/dashboard_agent.log"
echo "  tail -f logs/trace_pruning_agent.log"
echo "  tail -f logs/a2a_host_agent.log"
echo ""

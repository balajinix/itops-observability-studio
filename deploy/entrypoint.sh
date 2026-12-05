#!/usr/bin/env bash
# Starts every part of the demo inside one container, in dependency order, then serves the
# web UI on $PORT (Cloud Run sets it; 8090 by default). If a core process exits, the
# container exits too, so Cloud Run replaces it.
#
# Models: by default every agent uses Gemini on Vertex AI through the service account, so no
# keys are needed. GOOGLE_CLOUD_PROJECT must be set; GOOGLE_CLOUD_LOCATION defaults to asia-south1.
#   ORCHESTRATOR_MODEL  orchestrator (Google ADK), e.g. gemini-3.5-flash
#   LLM_MODEL           query and chart agents, a LiteLLM name, e.g. vertex_ai/gemini-3.5-flash
# To use watsonx instead, set LLM_MODEL=watsonx with WATSONX_APIKEY and WATSONX_PROJECT_ID.
# Optional: RITS_API_KEY (data lifecycle agent reads requests with rules without it),
#           SKIP_NARRATION=1 (no Listen button).
set -uo pipefail
cd /app
mkdir -p logs

export PYTHONPATH=/app/deploy/stubs${PYTHONPATH:+:$PYTHONPATH}
export GOOGLE_GENAI_USE_VERTEXAI=${GOOGLE_GENAI_USE_VERTEXAI:-TRUE}
export GOOGLE_CLOUD_LOCATION=${GOOGLE_CLOUD_LOCATION:-asia-south1}
export VERTEXAI_PROJECT=${VERTEXAI_PROJECT:-${GOOGLE_CLOUD_PROJECT:-}}
export VERTEXAI_LOCATION=${VERTEXAI_LOCATION:-$GOOGLE_CLOUD_LOCATION}
LLM_MODEL=${LLM_MODEL:-vertex_ai/gemini-3.5-flash}
if [ "$LLM_MODEL" != watsonx ]; then
    export QUERY_LLM_MODEL=${QUERY_LLM_MODEL:-$LLM_MODEL}
    export CHART_MODEL=${CHART_MODEL:-$LLM_MODEL} CHART_CRITIC_MODEL=${CHART_CRITIC_MODEL:-$LLM_MODEL}
fi
export WATSONX_URL=${WATSONX_URL:-https://us-south.ml.cloud.ibm.com}
export WATSONX_API_KEY=${WATSONX_API_KEY:-${WATSONX_APIKEY:-}}   # the query agent's name for it
export GRAPHQL_ENDPOINT=http://127.0.0.1:4000/
export GRAPHQL_AGENT_URL=http://127.0.0.1:8001/
# The schema mapping agent (8002) needs a toolkit that is not public, so it is left out.
export AGENT_URLS=${AGENT_URLS:-http://127.0.0.1:8001,http://127.0.0.1:8003,http://127.0.0.1:8004}
export HF_HUB_OFFLINE=1          # models were downloaded at build time
export PYTHONUNBUFFERED=1

pids=()
start() {  # start <name> <dir> <command...>: run in <dir>, log to logs/<name>.log
    local name=$1 dir=$2; shift 2
    (cd "$dir" && exec "$@") > "logs/$name.log" 2>&1 &
    pids+=($!)
    echo "started $name (pid $!)"
}
wait_port() {  # wait_port <port> <seconds>
    for _ in $(seq "$2"); do
        (echo > "/dev/tcp/127.0.0.1/$1") 2>/dev/null && return 0
        sleep 1
    done
    echo "port $1 did not open in $2 s" >&2
    return 1
}
fail() { echo "$1; last log lines:" >&2; tail -n 40 "logs/$2.log" >&2; exit 1; }

# 1. The demo database (restored into the image at build time)
touch logs/postgres.log && chown postgres logs/postgres.log   # Postgres runs as its own user
gosu postgres pg_ctl -D "$PGDATA" -o "-c listen_addresses=127.0.0.1 -p 5433" -l /app/logs/postgres.log -w start \
    || fail "Postgres did not start" postgres

# 2. GraphQL server
SOLIS_DATA_PG_URL=postgresql://solis_ro@127.0.0.1:5433/solis PORT=4000 \
    start graphql_server graphql_server node src/server.mjs
wait_port 4000 60 || fail "GraphQL server did not start" graphql_server

# 3. Agents
start graphql_agent graphql_query_agent .venv/bin/python -m app
start dashboard_agent dashboard_agent .venv/bin/python -m app
start trace_pruning_agent trace_pruning_agent .venv/bin/python -m app
if [ -z "${SKIP_NARRATION:-}" ]; then
    start narration_agent narration_agent .venv/bin/python -m app --port 8005
    unset 'pids[${#pids[@]}-1]'   # optional: the demo keeps running if it stops
fi
wait_port 8001 180 || fail "query agent did not start" graphql_agent
wait_port 8003 120 || fail "chart agent did not start" dashboard_agent
wait_port 8004 120 || fail "data lifecycle agent did not start" trace_pruning_agent

# 4. Orchestrator (reads the agents' cards when it starts, so it goes after them)
start orchestrator a2a_host_agent .venv/bin/adk web --host 127.0.0.1 --port 8080 .
wait_port 8080 120 || fail "orchestrator did not start" orchestrator

# 5. Web UI on the public port, last: Cloud Run sends traffic once this port is open
ADK_URL=http://127.0.0.1:8080 WEB_PORT=${PORT:-8090} \
    start web_ui . a2a_host_agent/.venv/bin/python web/server.py
echo "demo up on port ${PORT:-8090}"

# Copy every log to stdout so Cloud Logging has them, prefixed by file name
tail -n +1 -F logs/*.log &

wait -n "${pids[@]}"
echo "a process exited; stopping the container" >&2
exit 1

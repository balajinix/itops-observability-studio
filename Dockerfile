# One image that runs the whole demo: Postgres with the demo database, the GraphQL server,
# the agents, the orchestrator and the web UI. Built for a single Cloud Run instance (the
# orchestrator keeps sessions in memory). See deploy/README.md.
#
# The demo database comes in as a pg_dump at deploy/data/solis-demo.dump (not in git; the
# Cloud Build config copies it from a bucket first).
FROM postgres:16-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_COMPILE_BYTECODE=1 \
    HF_HOME=/opt/hf \
    PGDATA=/pgdata \
    APP=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git espeak-ng libsndfile1 \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /usr/local/bin/

WORKDIR /app

# ---- Python environments, one per agent (their dependencies conflict), cached by lock file
COPY a2a_host_agent/pyproject.toml a2a_host_agent/uv.lock a2a_host_agent/
COPY graphql_query_agent/pyproject.toml graphql_query_agent/uv.lock graphql_query_agent/.python-version graphql_query_agent/
COPY dashboard_agent/pyproject.toml dashboard_agent/uv.lock dashboard_agent/
COPY trace_pruning_agent/pyproject.toml trace_pruning_agent/uv.lock trace_pruning_agent/
COPY narration_agent/pyproject.toml narration_agent/uv.lock narration_agent/.python-version narration_agent/
RUN for d in a2a_host_agent dashboard_agent trace_pruning_agent narration_agent; do \
        (cd $d && uv sync --frozen --no-install-project --no-dev) || exit 1; \
    done
# The query agent's lock pins the CUDA build of torch (several GB); install the CPU build instead.
RUN cd graphql_query_agent \
    && skip=$(grep -oE '^name = "(nvidia-[a-z0-9-]+|triton|torch)"' uv.lock | sed -E 's/name = "(.*)"/--no-install-package \1/' | sort -u) \
    && uv sync --frozen --no-install-project --no-dev $skip \
    && tv=$(sed -n '/^name = "torch"$/{n;s/version = "\(.*\)"/\1/p;}' uv.lock) \
    && uv pip install --python .venv/bin/python "torch==$tv" --index-url https://download.pytorch.org/whl/cpu

# Models fetched once at build time, not on the first request
RUN graphql_query_agent/.venv/bin/python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-mpnet-base-v2')" \
    && narration_agent/.venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('hexgrad/Kokoro-82M')"

# ---- GraphQL server
COPY graphql_server/package.json graphql_server/package-lock.json graphql_server/
RUN cd graphql_server && npm ci --omit=dev
COPY graphql_server graphql_server
RUN cd graphql_server && mkdir -p fixtures && node scripts/build_schema.mjs && node scripts/build_slices.mjs

# ---- Demo database, restored into the image (read-only at run time, so nothing is lost on restart)
COPY deploy/data/solis-demo.dump /tmp/solis-demo.dump
RUN mkdir -p $PGDATA && chown postgres:postgres $PGDATA \
    && gosu postgres initdb -D $PGDATA --auth=trust -U postgres >/dev/null \
    && gosu postgres pg_ctl -D $PGDATA -o "-c listen_addresses=127.0.0.1 -p 5433" -w start \
    && gosu postgres psql -p 5433 -v ON_ERROR_STOP=1 -c "CREATE DATABASE solis" \
         -c "CREATE ROLE solis_ro LOGIN" \
    && gosu postgres psql -p 5433 -d solis -c "ALTER ROLE solis_ro SET default_transaction_read_only = on" \
    && gosu postgres pg_restore -p 5433 -d solis --no-owner /tmp/solis-demo.dump \
    && gosu postgres psql -p 5433 -d solis -c "GRANT USAGE ON SCHEMA recorded, itom, itbench TO solis_ro" \
         -c "GRANT SELECT ON ALL TABLES IN SCHEMA recorded, itom, itbench TO solis_ro" \
    && gosu postgres pg_ctl -D $PGDATA -m fast -w stop \
    && rm /tmp/solis-demo.dump

# ---- The code (last, so code changes rebuild only this layer)
COPY . .
RUN chmod +x deploy/entrypoint.sh && mkdir -p logs web/dashboards

EXPOSE 8090
ENTRYPOINT ["/app/deploy/entrypoint.sh"]

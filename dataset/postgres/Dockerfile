# Copyright IBM Corp. 2025, 2026
# Postgres with python3, so build_db.sh (and datasim's loader, which shells out to psql) can run
# inside the database's own container.
FROM postgres:16
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*

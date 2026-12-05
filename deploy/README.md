# Deploying to Google Cloud Run

The whole demo runs in one container: Postgres (the demo database, restored into the image),
the GraphQL server, the query, chart, data lifecycle and narration agents, the orchestrator and
the web UI. `deploy/entrypoint.sh` starts them in order; the web UI is the public port (8090).

It runs as **one** Cloud Run instance (`--max-instances 1`), because the orchestrator keeps
conversations in memory, and scales to zero when idle (the first request after that waits
1–2 minutes while everything starts).

## Models

All agents use Gemini on Vertex AI through the service account, so no API keys are stored.
`ORCHESTRATOR_MODEL` sets the orchestrator's model and `LLM_MODEL` the query and chart agents'
(a LiteLLM name such as `vertex_ai/gemini-2.5-flash`). Spoken summaries fall back to extracts
of the answer, and the schema mapping agent is not included (its toolkit is not public).

## One-time setup

```sh
P=PROJECT; R=asia-south1
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  aiplatform.googleapis.com storage.googleapis.com --project $P
gcloud artifacts repositories create apps --repository-format=docker --location=$R --project $P
gcloud storage buckets create gs://$P-itops-data --location=$R --project $P
gcloud storage cp solis-demo.dump gs://$P-itops-data/     # pg_dump -Fc of schemas recorded, itom, itbench
gcloud iam service-accounts create itops-studio --project $P
gcloud projects add-iam-policy-binding $P --role roles/aiplatform.user \
  --member serviceAccount:itops-studio@$P.iam.gserviceaccount.com
```

The service account needs only `roles/aiplatform.user` (to call Gemini).

## Deploy

```sh
PROJECT=PROJECT bin/deploy             # build on Cloud Build, then deploy
PROJECT=PROJECT bin/deploy --no-build  # redeploy the current image with new settings
MIN_INSTANCES=1 PROJECT=PROJECT bin/deploy --no-build   # keep it warm (costs ~$200/month)
```

Logs: every process's log goes to Cloud Logging, prefixed with its file name.

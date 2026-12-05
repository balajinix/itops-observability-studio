# Data lifecycle agent (Trace Pruning Agent)

Reduces stored trace data by sampling, without losing the traces that matter. Runs as an A2A
agent on port 8004; the orchestrator calls it "Trace Pruning Agent".

For each request it:

1. reads the request (which action, sampling rate, service, method). The language model does
   this, and a rule-based reader takes over if the model is unavailable;
2. fetches the traces through the demo's GraphQL API (`itbench_traces`);
3. compares the sampling methods, or applies one, in plain seeded Python (`app/sampling.py`);
4. answers with a table of results, the GraphQL query it ran, and the kept traces as JSON.

## Sampling methods

Every method keeps the same number of traces (the rate times the number of traces), so they are
compared on equal storage.

| Method | Keeps |
|---|---|
| Random | a random share of traces |
| Errors first | every trace with an error, then a random share |
| Errors and slow first | traces with an error and the slowest tenth, then a random share |
| Every endpoint | at least one trace per endpoint, then a random share |

Each is scored on the share it keeps of the traces with an error, of the slowest tenth of traces,
of the services and of the endpoints. The score is the mean of the four. Data saved is the share
of calls (spans) dropped. The demo's data is read-only, so applying a method returns the sample
and deletes nothing.

The demo has no cost data, so cost questions get an answer saying so. (Earlier versions read
Kubecost and sampled trace files on a remote service; neither exists in the demo.)

## Settings

`GRAPHQL_ENDPOINT` (default `http://127.0.0.1:4000/`), `GRAPHQL_AUTH_TOKEN`, `TRACE_LIMIT`
(traces fetched, default 2000), `SAMPLING_SEED`, `RITS_API_KEY` and `DLM_AGENT_LLM_MODEL` for the
model that reads requests.

## Tests

```bash
cd trace_pruning_agent && python -m pytest -q tests
```

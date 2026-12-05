# Web UI

The demo's own interface to the agents. It replaces the Google ADK dev UI, which is still
available on port 8080 at `/dev-ui` for debugging.

The page has two panels:

- **Conversation** (left): the example-question menu, the input box and "New conversation" at
  the top, then the questions and answers. Each answer opens with a **spoken summary** bar: the
  narration agent condenses the answer into a short story as soon as it arrives, and Listen
  plays it while the sentence being spoken is highlighted. Below it are the steps the agents
  took (the task, the agent's answer, the GraphQL query it ran, how many records came back, the
  field mapping and the time taken), which stay open above the answer, then the answer and
  chips naming the agents used and how long it took. The page never says which agent will
  answer a question: the orchestrator decides, and the agent flow shows it.
- **Graphs** (right), both shown at once:
  - **Agent flow**: the path of the current request, lit up step by step as it runs. It goes
    from you to the orchestrator, the agent it chose, the GraphQL API, the root fields the query
    used and the products behind them. The narration agent lights up when a summary is made.
  - **Data panel**: the records a query returned, as a graph. Records with an id or a name are
    nodes, nesting is edges, and a record seen twice (for example a host many pods run on) is
    one node. A schema mapping is drawn as links between the two products' fields. Click a node
    to see its values. A chart from the chart agent is shown here too, in place of the graph
    (click it to enlarge), and the conversation keeps a link back to it. "Show in the data
    graph" in an earlier answer's steps draws that answer's data or chart again.

A strip under the title says how SREs use the studio and names its use cases: question
answering, IT automation analysis, data to dashboard and backend for frontend.

The data panel has two actions:
- **Explain this view** (chart to speech): the narration agent explains the chart (from its image
  and the answer) or the data graph (from counts the page computes) in one or two sentences, keeps
  only numbers those facts state, and reads it aloud.
- **Make this a dashboard**: saves the view's GraphQL queries, and the chart agent's Vega-Lite
  spec for a chart, as a dashboard at `/dashboards/<id>`. The dashboard page runs the queries
  through `/api/graphql` each time it loads and draws the chart from the live rows (bar, line and
  area marks) or a table, so it can be embedded with the iframe snippet it gives and used again
  without asking the agents. Dashboards are saved as JSON in `web/dashboards/` (`DASHBOARD_DIR`).

Below about 1100px wide the two panels stack.

## Run

`start_all_agents.sh` starts it on port 8090 (`WEB_PORT`), in front of the orchestrator on 8080.
On its own:

```bash
ADK_URL=http://127.0.0.1:8080 WEB_PORT=8090 a2a_host_agent/.venv/bin/python web/server.py
```

It needs FastAPI, uvicorn and httpx, which the orchestrator's environment already has.

## How it works

`server.py` serves `static/` and forwards the page's requests to the orchestrator.
`/api/run` streams the orchestrator's `/run_sse` events. It first turns each one into a
simple UI event (`call`, `result`, `chart`, `answer` or `error`), pulling the GraphQL queries,
returned data and field mappings out of the agents' replies. Charts are fetched from the
session's artifacts. `/api/narrate` sends an answer to the narration agent (`NARRATOR_URL`,
port 8005) and returns the spoken summary, its audio and each sentence's timing. The browser code is plain JavaScript in `static/app.js`, drawn with
vis-network. The libraries are kept in `static/vendor/` with their licences, so the page needs
no internet access.

## Tests

```bash
cd web && python -m pytest -q tests
```

`tests/agent_replies.json` holds one real reply of each kind (chart, query and schema mapping),
recorded from the demo.

// ITOps Observability Studio: the browser side.
//
// One question = one POST to /api/run, which streams UI events (see web/server.py simplify):
// call -> result for each agent the orchestrator uses, chart, and answer. The conversation shows
// the steps of a request live under the question, then the answer, with the steps folded away
// under it. The right panel shows two graphs at once: the agent flow (who asked whom, which
// GraphQL fields and products the data came from) and the data graph (the records a query
// returned and how they nest). Which agent handles a question comes only from these events.
"use strict";

const COLORS = {
  text: "#1b1f24", muted: "#5d6671", border: "#d5dae0", faint: "#e6e9ed", bg: "#ffffff",
  primary: "#1f5fd1", ok: "#1a7f37", bad: "#c62828",
  data: "#1f5fd1",
};
// Categorical colours for the data graph, chosen to read on white.
const PALETTE = ["#1f5fd1", "#c2410c", "#0b7f86", "#7c3aed", "#a16207", "#be185d", "#15803d", "#475569"];

const AGENTS = {
  "Dashboard_Visualization_Agent": { label: "Chart agent", color: "#c2410c", does: "draws charts from live data" },
  "GraphQL Query Agent": { label: "Query agent", color: "#7c3aed", does: "writes and runs GraphQL queries" },
  "GraphQL_Schema_Mapping_Agent": { label: "Schema mapping agent", color: "#0b7f86", does: "maps fields between products" },
  "Trace Pruning Agent": { label: "Data lifecycle agent", color: "#a16207", does: "compares trace sampling methods and applies one" },
};
// The narration agent is asked by the page (the Listen button), not by the orchestrator.
const NARRATOR = { label: "Narration agent", color: "#be185d", does: "turns an answer into a short spoken summary and reads it aloud" };
const PRODUCTS = ["Concert", "Instana", "Turbonomic", "Kubernetes", "ServiceNow", "Apptio", "watsonx Orchestrate"];

// Example questions for the menu, in the order an SRE would ask them while looking after an
// application: triage, risk, linking the tools, acting, preventing, and the cost of keeping
// traces. Which agent answers is not stated here: the orchestrator decides, and the agent flow
// shows it.
const STARTERS = [
  ["1 · Triage", [
    "Which application events are open right now, and what problem does each report?",
    "Visualize the open application events by severity",
  ]],
  ["2 · Risk", [
    "Which CVE findings are open for the airline application, and which image does each affect?",
    "Visualize the open CVE findings for the airline application by priority",
  ]],
  ["3 · Link the tools", [
    "Map the application names in the vulnerability findings to the monitored applications",
  ]],
  ["4 · Act", [
    "Which resource actions are pending for the airline application, and what would each one change?",
    "Visualize the pending actions by action type",
  ]],
  ["5 · Prevent", [
    "Which certificates expire soonest?",
    "What SLOs are defined for the applications, and what are their targets?",
  ]],
  ["6 · Keep the right traces", [
    "Compare trace sampling methods at a 30% sampling rate",
    "Apply errors and slow first sampling at 30%",
  ]],
  ["More questions", [
    "Which incidents were raised, and which services did they affect?",
    "Which services are monitored, and what endpoints does each have?",
    "Which container pods are there, and which hosts and services do they depend on?",
    "Which vulnerabilities affect public access points?",
    "Show applications with highest number of CVEs",
    "Visualize the number of pending resource actions by severity",
  ]],
];

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const md = (s) => DOMPurify.sanitize(marked.parse(String(s ?? "")));
const agentInfo = (name) => AGENTS[name] || { label: name || "agent", color: COLORS.muted, does: "" };

const state = { session: null, busy: false, run: null, flow: null, data: null, view: null };

// ---- start-up -------------------------------------------------------------------------------

async function init() {
  try {
    const cfg = await (await fetch("/api/config")).json();
    if (cfg.title) { document.title = cfg.title; $("#title").textContent = cfg.title; }
  } catch { /* the page still works with the default title */ }
  renderStarters();
  state.flow = new FlowGraph($("#flow-graph"));
  state.data = new DataGraph($("#data-graph"));
  renderFlowLegend();
  updateDataView();
  watchSize();
  await newSession();
  $("#composer").addEventListener("submit", (e) => { e.preventDefault(); ask($("#input").value); });
  $("#input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask($("#input").value); }
  });
  $("#new-session").addEventListener("click", resetConversation);
  $("#fit-flow").addEventListener("click", () => state.flow.fit());
  $("#fit-data").addEventListener("click", () => state.data.fit());
  $("#explain-view").addEventListener("click", explainView);
  $("#make-dashboard").addEventListener("click", makeDashboard);
  $("#lightbox").addEventListener("click", () => { $("#lightbox").hidden = true; });
  $("#data-chart img").addEventListener("click", (e) => { $("#lightbox img").src = e.target.src; $("#lightbox").hidden = false; });
}

async function newSession() {
  try {
    const r = await fetch("/api/sessions", { method: "POST" });
    if (!r.ok) throw new Error(String(r.status));
    state.session = (await r.json()).id;
    setStatus("ok", "orchestrator ready");
  } catch {
    state.session = null;
    setStatus("bad", "orchestrator unreachable");
  }
}

function setStatus(kind, text) {
  const el = $("#status");
  el.className = `status status--${kind}`;
  el.textContent = text;
}

// Choosing an example puts it in the input box, where it can be read or edited before asking.
function renderStarters() {
  const sel = $("#starters");
  let n = 0;
  sel.insertAdjacentHTML("beforeend", STARTERS.map(([stage, qs]) => `<optgroup label="${esc(stage)}">`
    + qs.map((q) => `<option value="${esc(q)}">${stage === "More questions" ? "" : `${++n}. `}${esc(q)}</option>`).join("")
    + "</optgroup>").join(""));
  sel.addEventListener("change", () => {
    if (!sel.value) return;
    $("#input").value = sel.value;
    sel.value = "";
    $("#input").focus();
  });
}

// Chart to speech: the narration agent explains the chart or the data graph on screen.
async function explainView() {
  const run = state.view, chart = state.data.chart, box = $("#explain-box");
  const btn = $("#explain-view");
  btn.disabled = true; btn.textContent = "🔊 Preparing…";
  $("#dashboard-box").hidden = true;
  state.flow.narrate();
  const question = run ? run.question : $("#data-meta").textContent;
  const facts = chart
    ? `Question: ${question}\nChart title: ${chart.alt}\nAnswer: ${(run && run.answerText || "").slice(0, 3000)}`
    : `Question: ${question}\n${state.data.facts()}`;
  try {
    const r = await fetch("/api/explain", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind: chart ? "chart" : "graph", title: chart ? chart.alt : question, facts,
        session_id: state.session, chart: chart ? chart.name : null }) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.detail || `HTTP ${r.status}`);
    const sentences = out.sentences || [];
    const written = String(out.story || "").split(/(?<=[.!?])\s+(?=[A-Z0-9"'(])/).filter(Boolean);
    const shown = written.length === sentences.length ? written : sentences.map((x) => x.text);
    box.innerHTML = `<button class="box-close" type="button" aria-label="Close">×</button>
      <p>${shown.map((t, i) => `<span data-i="${i}">${esc(t)}</span>`).join(" ")}</p>
      <div class="note">${chart ? "Explained from the chart image and the answer" : "Explained from the records in the graph"} · read by the narration agent</div>
      <audio preload="auto" hidden></audio>`;
    box.hidden = false;
    box.querySelector(".box-close").addEventListener("click", () => { box.querySelector("audio").pause(); box.hidden = true; });
    const audio = box.querySelector("audio"), spans = [...box.querySelectorAll("span[data-i]")];
    audio.addEventListener("timeupdate", () => sentences.forEach((x, i) => spans[i]?.classList.toggle("now", audio.currentTime >= x.start && audio.currentTime < x.end)));
    audio.src = out.audio;
    audio.play().catch(() => {});
    state.flow.narrated(false);
  } catch (e) {
    box.innerHTML = `<button class="box-close" type="button" aria-label="Close">×</button><p class="msg--error">Could not explain this view (${esc(e.message)}).</p>`;
    box.hidden = false;
    box.querySelector(".box-close").addEventListener("click", () => { box.hidden = true; });
    state.flow.narrated(true);
  }
  btn.textContent = "🔊 Explain this view"; btn.disabled = state.data.empty;
}

// The orchestrator sometimes narrows the query's rows before it hands them to the chart agent
// (only the open events, say), so the saved query alone would draw more than the chart did. Any
// field that holds one value in every row the chart agent was given becomes a filter in the
// saved spec, so the dashboard draws the same rows.
function withChartFilters(spec, task) {
  const m = /\[[\s\S]*\]/.exec(task || "");
  let rows;
  try { rows = m ? JSON.parse(m[0]) : null; } catch { rows = null; }
  if (!Array.isArray(rows) || rows.length < 2 || typeof rows[0] !== "object") return spec;
  const used = new Set(Object.values(spec.encoding || {}).map((e) => e && e.field));
  const filters = [];
  for (const k of Object.keys(rows[0])) {
    const vals = new Set(rows.map((r) => r && r[k]));
    const v = rows[0][k];
    if (vals.size === 1 && !used.has(k) && (typeof v === "string" || typeof v === "number" || typeof v === "boolean"))
      filters.push({ filter: { field: k, equal: v } });
  }
  return filters.length ? { ...spec, transform: [...(spec.transform || []), ...filters] } : spec;
}

// Data to dashboard, and backend for frontend: save the view's GraphQL queries (and the chart's
// spec) as a dashboard page that runs the queries live through this backend each time it loads.
async function makeDashboard() {
  const run = state.view, box = $("#dashboard-box"), btn = $("#make-dashboard");
  if (!run || !run.queries.length) return;
  btn.disabled = true;
  $("#explain-box").hidden = true;
  let spec = state.data.chart && run.specs.length ? run.specs[run.specs.length - 1].spec : null;
  if (spec) spec = withChartFilters(spec, run.chartTask);
  try {
    const r = await fetch("/api/dashboards", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: run.question, queries: [...new Set(run.queries)], spec }) });
    const out = await r.json();
    if (!r.ok) throw new Error(out.detail || `HTTP ${r.status}`);
    box.innerHTML = `<button class="box-close" type="button" aria-label="Close">×</button>
      <h3>Dashboard saved</h3>
      <div>It runs this view's GraphQL ${run.queries.length > 1 ? "queries" : "query"} live through the studio's backend each time it loads, ${spec ? "and draws the chart from the rows" : "and shows the records"}, so it can be embedded in any page and used again without asking the agents.</div>
      <div class="row"><a href="${esc(out.url)}" target="_blank" rel="noopener">Open the dashboard ↗</a>
        <button class="btn btn--ghost btn--small copy" type="button">Copy embed code</button></div>
      <pre>${esc(out.embed)}</pre>
      <div class="note">GraphQL</div><pre>${esc([...new Set(run.queries)].join("\n\n"))}</pre>`;
    box.hidden = false;
    box.querySelector(".box-close").addEventListener("click", () => { box.hidden = true; });
    box.querySelector(".copy").addEventListener("click", (e) => { navigator.clipboard?.writeText(out.embed); e.target.textContent = "Copied"; });
  } catch (e) {
    box.innerHTML = `<button class="box-close" type="button" aria-label="Close">×</button><p class="msg--error">Could not save the dashboard (${esc(e.message)}).</p>`;
    box.hidden = false;
    box.querySelector(".box-close").addEventListener("click", () => { box.hidden = true; });
  }
  btn.disabled = false;
}

async function resetConversation() {
  if (state.busy) return;
  $("#messages").querySelectorAll(".msg").forEach((m) => m.remove());
  $("#welcome").hidden = false;
  $("#input").value = "";
  state.flow.reset();
  state.data.clear();
  updateDataView("");
  await newSession();
}

const legendDot = (c, t, sq) => `<span><i class="${sq ? "sq" : ""}" style="background:${c}"></i>${esc(t)}</span>`;

function renderFlowLegend() {
  $("#flow-legend").innerHTML = [...Object.values(AGENTS), NARRATOR].map((a) => legendDot(a.color, a.label, true)).join("")
    + legendDot(COLORS.data, "GraphQL field") ;
}

// The data graph's empty message, legend and caption follow what it holds. `question`, when
// given, names the request the drawn data belongs to.
const DATA_EMPTY = "Ask a question that returns data, and the records it returned, and how they connect, appear here.";

function updateDataView(question, finished = false) {
  const empty = state.data.empty, chart = state.data.chart;
  $("#data-chart").hidden = !chart;
  $("#data-title").textContent = chart ? "Chart" : "Data graph";
  $("#explain-view").disabled = empty;
  $("#make-dashboard").disabled = empty || !(state.view && state.view.queries.length);
  if (empty || question !== undefined) { $("#explain-box").hidden = true; $("#dashboard-box").hidden = true; }
  $("#data-graph").style.visibility = chart ? "hidden" : "";
  if (chart) {
    const img = $("#data-chart img");
    if (img.getAttribute("src") !== chart.src) { img.src = chart.src; img.alt = chart.alt; }
    $("#data-chart figcaption").textContent = chart.alt;
  }
  $("#data-empty").hidden = !empty;
  $("#data-empty").textContent = finished ? "This request returned no records to draw." : DATA_EMPTY;
  if (question !== undefined) { $("#data-meta").textContent = question; $("#data-meta").title = question; }
  const ring = state.data.hasErrors()
    ? `<span><i style="background:#fff;border:3px solid ${COLORS.bad};width:12px;height:12px"></i>error</span>` : "";
  $("#data-legend").innerHTML = empty || chart ? "" : state.data.groups().map(([g, c]) => legendDot(c, g)).join("") + ring;
}

// Both graphs share the right panel, so each one is redrawn and fitted when its area changes
// size (a window resize, the layout stacking on a narrow screen, the legend wrapping).
function watchSize() {
  const pending = new Map();
  const ro = new ResizeObserver((entries) => {
    for (const e of entries) {
      const g = e.target.id === "flow-graph" ? state.flow : state.data;
      clearTimeout(pending.get(g));
      pending.set(g, setTimeout(() => g.redraw(), 120));
    }
  });
  ro.observe($("#flow-graph"));
  ro.observe($("#data-graph"));
}

// ---- asking a question ----------------------------------------------------------------------

async function ask(text) {
  text = String(text || "").trim();
  if (!text || state.busy) return;
  if (!state.session) await newSession();
  if (!state.session) return addBotError("The orchestrator can't be reached.");
  state.busy = true;
  $("#send").disabled = true;
  $("#input").value = "";
  $("#welcome").hidden = true;

  addUserMessage(text);
  const bot = addBotMessage();
  const run = new Run(text, bot);
  state.run = run;
  state.view = null;
  state.flow.beginQuestion();
  state.data.clear();
  updateDataView(text);

  try {
    const r = await fetch("/api/run", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: state.session, text }),
    });
    if (!r.ok || !r.body) throw new Error(`HTTP ${r.status}`);
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        const line = block.split("\n").find((l) => l.startsWith("data:"));
        if (line) { try { run.handle(JSON.parse(line.slice(5))); } catch (e) { console.error(e); } }
      }
    }
  } catch (e) {
    run.handle({ type: "error", error: `The request failed (${e.message}).` });
  }
  run.finish();
  state.busy = false;
  $("#send").disabled = false;
  $("#input").focus();
}

class Run {
  constructor(question, bot) {
    this.question = question;
    this.bot = bot;
    this.t0 = performance.now();
    this.steps = new Map();     // call id -> step element
    this.n = 0;
    this.agents = new Set();
    this.charts = new Set();
    this.fields = new Map();    // root field -> source
    this.answered = false;
    this.failed = false;
    this.drawn = [];            // the data and mappings returned, to redraw this turn's data graph
    this.queries = [];          // the GraphQL queries the agents ran, for a dashboard
    this.specs = [];            // the chart agent's Vega-Lite specs, for a dashboard
    this.trace = bot.querySelector(".trace");
  }

  handle(ev) {
    if (ev.done) return;
    if (ev.type === "call") this.onCall(ev);
    else if (ev.type === "result") this.onResult(ev);
    else if (ev.type === "tool") this.addStep({ title: `Tool: ${ev.name}`, body: `<pre>${esc(JSON.stringify(ev.args, null, 2))}</pre>` });
    else if (ev.type === "chart") this.addChart(ev.name);
    else if (ev.type === "answer") this.onAnswer(ev);
    else if (ev.error) this.onError(ev.error);
  }

  onCall(ev) {
    const a = agentInfo(ev.agent);
    this.agents.add(ev.agent);
    const el = this.addStep({
      title: `Orchestrator → ${a.label}`, color: a.color, cls: "step--running", open: true,
      body: `<div class="step__label">Task</div><div>${esc(ev.task)}</div>`,
    });
    el.dataset.t0 = String(performance.now());
    this.steps.set(ev.id, el);
    if (ev.agent === "Dashboard_Visualization_Agent") this.chartTask = ev.task || "";
    state.flow.call(ev.agent, this.n);
  }

  onResult(ev) {
    const el = this.steps.get(ev.id) || this.addStep({ title: "Agent answered", open: true });
    const agent = [...this.agents].pop();
    el.classList.remove("step--running");
    el.classList.add(ev.failed ? "step--bad" : "step--ok");
    if (ev.failed) this.failed = true;
    const secs = (performance.now() - Number(el.dataset.t0 || performance.now())) / 1000;
    el.querySelector(".step__time").textContent = `${secs.toFixed(1)} s`;
    const body = el.querySelector(".step__body");
    let html = "";
    if (ev.summary) html += `<div class="step__label">${ev.failed ? "Problem" : "Answer"}</div><div class="md">${md(ev.summary)}</div>`;
    this.queries.push(...(ev.queries || []));
    this.specs.push(...(ev.specs || []));
    for (const q of ev.queries || []) {
      const fields = rootFields(q);
      fields.forEach((f) => this.fields.set(f, true));
      html += `<div class="step__label">GraphQL query · ${fields.map((f) => fieldChip(f)).join(" ")}</div><pre>${esc(q)}</pre>`;
    }
    if (ev.mapping) {
      const L = ev.mapping.links;
      html += `<div class="step__label">Field mapping · ${L.length} link${L.length === 1 ? "" : "s"}</div><ul class="maplist">` +
        L.slice(0, 12).map((l) => `<li><code>${esc(shortField(l.source))}</code> → <code>${esc(l.table)}.${esc(shortField(l.target))}</code></li>`).join("") +
        `</ul>${L.length > 12 ? `<div class="muted">and ${L.length - 12} more</div>` : ""}` +
        `<div><a href="#" class="show-data">show in the data graph</a></div>`;
    }
    if (ev.data) {
      const n = countRecords(ev.data);
      html += `<div class="step__label">Data</div><div>${n} record${n === 1 ? "" : "s"} returned` +
        ` · <a href="#" class="show-data">show in the data graph</a></div>`;
    }
    body.insertAdjacentHTML("beforeend", html);
    body.querySelector(".show-data")?.addEventListener("click", (e) => { e.preventDefault(); this.showData(); });
    (ev.charts || []).forEach((c) => this.addChart(c));
    // The chart agent gets its data from the query agent itself.
    const viaQueryAgent = /from the GraphQL query agent/i.test(ev.summary || "");
    const mapped = ev.mapping ? [ev.mapping.name, ...ev.mapping.links.map((l) => l.table)].filter(Boolean) : [];
    state.flow.result(agent, (ev.queries || []).flatMap(rootFields), ev.failed, viaQueryAgent, mapped);
    if (ev.data || ev.mapping) state.view = this;
    if (ev.data) { this.drawn.push({ data: ev.data }); state.data.add(ev.data); }
    if (ev.mapping) { this.drawn.push({ mapping: ev.mapping }); state.data.addMapping(ev.mapping); }
    if (ev.data || ev.mapping) updateDataView();
  }

  // Draw this turn's data again, for a link in an earlier answer's steps.
  showData() {
    if (state.busy && state.run !== this) return;
    state.data.clear();
    for (const d of this.drawn) d.data ? state.data.add(d.data) : state.data.addMapping(d.mapping);
    if (this.chartList?.length) state.data.showChart(this.chartList[this.chartList.length - 1]);
    state.view = this;
    updateDataView(this.question, true);
    $("#data-graph").scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  onAnswer(ev) {
    this.answered = true;
    this.answerText = [this.answerText, ev.text].filter(Boolean).join("\n\n");
    this.bot.querySelector(".thinking")?.remove();
    this.bot.querySelector(":scope > .md").insertAdjacentHTML("beforeend", md(ev.text));
    this.foldSteps();
    state.flow.answer();
  }

  onError(msg) {
    this.failed = true;
    this.bot.querySelector(".thinking")?.remove();
    this.bot.querySelector(":scope > .md").insertAdjacentHTML("beforeend", `<p class="msg--error">${esc(msg)}</p>`);
    this.addStep({ title: "Error", cls: "step--bad", body: `<div>${esc(msg)}</div>`, open: true });
    this.foldSteps();
  }

  // Once there is an answer (or an error), the steps fold away above it, in the order they
  // happened, so the answer is in view; their heading opens them again.
  foldSteps() {
    const box = this.bot.querySelector(".steps");
    if (!box.classList.contains("steps--live")) return;
    box.classList.remove("steps--live");
    box.open = false;
    this.labelSteps();
    box.addEventListener("toggle", () => this.labelSteps());
  }

  labelSteps(secs) {
    const box = this.bot.querySelector(".steps");
    if (secs !== undefined) this.secs = secs;
    const n = `${this.n} step${this.n === 1 ? "" : "s"}`;
    box.querySelector("summary").textContent = box.classList.contains("steps--live")
      ? `Steps so far (${this.n})`
      : `${box.open ? "Hide" : "Show"} the ${n} taken${this.secs ? ` · ${this.secs.toFixed(1)} s` : ""}`;
  }

  // A chart is drawn in the data panel on the right, not in the conversation, which keeps a
  // one-line pointer that brings it back.
  addChart(name) {
    if (this.charts.has(name)) return;
    this.charts.add(name);
    const chart = { name, alt: name.replace(/_[0-9a-f]{6}\.png$/, "").replace(/_/g, " "),
      src: `/api/artifacts/${encodeURIComponent(state.session)}/${encodeURIComponent(name)}` };
    this.chartList = [...(this.chartList || []), chart];
    if (state.run === this) { state.view = this; state.data.showChart(chart); updateDataView(this.question); }
    const box = this.bot.querySelector(":scope > .charts");
    if (!box.querySelector(".chart-note")) {
      box.insertAdjacentHTML("beforeend", '<p class="chart-note"><a href="#">The chart is shown in the data panel →</a></p>');
      box.querySelector(".chart-note a").addEventListener("click", (e) => { e.preventDefault(); this.showData(); });
    }
  }

  addStep({ title, body = "", color, cls = "", open = false }) {
    this.n += 1;
    const el = document.createElement("li");
    el.innerHTML = `<details class="step ${cls}" ${open ? "open" : ""}>
      <summary><span class="step__n">${this.n}</span><span class="step__title">${esc(title)}</span><span class="step__time"></span></summary>
      <div class="step__body">${body}</div></details>`;
    const d = el.firstElementChild;
    if (color && !cls.includes("answer")) d.style.borderLeftColor = color;
    this.trace.appendChild(el);
    this.labelSteps();
    if (this.bot.querySelector(".steps").classList.contains("steps--live")) el.scrollIntoView({ block: "nearest" });
    return d;
  }

  // The spoken summary: prepared as soon as the answer arrives, played from the bar at the top of
  // the answer. The narration agent condenses the answer into a short story and reads it aloud.
  async prepareListen() {
    const bar = this.bot.querySelector(":scope > .listen-bar");
    bar.hidden = false;
    bar.innerHTML = `<button class="listen-btn" disabled><span class="listen-btn__icon" aria-hidden="true">🔊</span>
      <span class="listen-btn__label">Preparing a spoken summary…</span></button>
      <div class="listen-story" hidden></div><audio preload="auto" hidden></audio>`;
    const btn = bar.querySelector(".listen-btn"), label = bar.querySelector(".listen-btn__label");
    const storyBox = bar.querySelector(".listen-story"), audio = bar.querySelector("audio");
    state.flow.narrate();
    let out;
    try {
      const r = await fetch("/api/narrate", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: this.answerText }) });
      out = await r.json();
      if (!r.ok) throw new Error(out.detail || `HTTP ${r.status}`);
    } catch (e) {
      label.textContent = "Spoken summary unavailable";
      btn.title = e.message;
      bar.classList.add("listen-bar--failed");
      state.flow.narrated(true);
      return;
    }
    state.flow.narrated(false);
    const secs = Math.round((out.timing || {}).audio_s || 0);
    const ready = `Listen to the summary · ${secs} s`;
    const sentences = out.sentences || [];
    // Show the summary as written ("CVE", "30%"), not as spelled out for the voice ("C V E",
    // "30 percent"), when it splits into the same sentences the voice timed.
    const written = String(out.story || "").split(/(?<=[.!?])\s+(?=[A-Z0-9"'(])/).filter(Boolean);
    const shown = written.length === sentences.length ? written : sentences.map((x) => x.text);
    const source = out.story_source === "model" ? "Summarised by a language model and checked against the answer"
      : out.story_source === "extract" ? "Taken from the answer" : "The answer, read as it is";
    storyBox.innerHTML = `<p>${shown.map((t, i) => `<span data-i="${i}">${esc(t)}</span>`).join(" ") || esc(out.story || out.script)}</p>
      <div class="listen-story__note">${esc(source)} · read by the ${out.engine === "kokoro-82m" ? "Kokoro" : esc(out.engine || "")} voice on the server</div>`;
    const spans = [...storyBox.querySelectorAll("span[data-i]")];
    audio.src = out.audio;
    label.textContent = ready;
    btn.disabled = false;
    btn.addEventListener("click", () => {
      if (audio.paused) { storyBox.hidden = false; audio.play(); state.flow.narrate(); } else audio.pause();
    });
    audio.addEventListener("play", () => { label.textContent = "Pause"; bar.classList.add("listen-bar--playing"); });
    audio.addEventListener("pause", () => { label.textContent = ready; bar.classList.remove("listen-bar--playing"); });
    audio.addEventListener("ended", () => { label.textContent = `Listen again · ${secs} s`; spans.forEach((x) => x.classList.remove("now")); });
    audio.addEventListener("timeupdate", () => {
      const t = audio.currentTime;
      sentences.forEach((s, i) => spans[i]?.classList.toggle("now", t >= s.start && t < s.end));
    });
  }

  finish() {
    const secs = (performance.now() - this.t0) / 1000;
    if (!this.answered && !this.failed) this.onError("The orchestrator finished without an answer.");
    this.bot.querySelector(".thinking")?.remove();
    this.foldSteps();
    this.labelSteps(secs);
    if (state.data.empty) updateDataView(undefined, true);
    const chips = [...this.agents].map((a) => { const i = agentInfo(a); return `<span class="chip"><i style="background:${i.color}"></i>${esc(i.label)}</span>`; });
    chips.push(`<span class="chip">${secs.toFixed(1)} s</span>`);
    const meta = this.bot.querySelector(":scope > .msg__meta");
    meta.innerHTML = chips.join("");
    if (this.answered && this.answerText) this.prepareListen();
    state.flow.finish(this.failed);
  }
}

function addUserMessage(text) {
  const el = document.createElement("div");
  el.className = "msg msg--user";
  el.textContent = text;
  $("#messages").appendChild(el);
}

function addBotMessage() {
  const el = document.createElement("div");
  el.className = "msg msg--bot";
  // Steps first, then the answer below them: the steps stay in place once the answer arrives.
  el.innerHTML = '<div class="listen-bar" hidden></div><details class="steps steps--live" open><summary>Steps so far (0)</summary><ol class="trace"></ol></details>'
    + '<div class="md"><p class="thinking">Working</p></div><div class="charts"></div><div class="msg__meta"></div>';
  $("#messages").appendChild(el);
  // The question box is at the top, so bring the new question to the top of the conversation.
  (el.previousElementSibling || el).scrollIntoView({ block: "start" });
  return el;
}

function addBotError(text) {
  const el = addBotMessage();
  el.querySelector(":scope > .md").innerHTML = `<p class="msg--error">${esc(text)}</p>`;
  el.querySelector(".steps").remove();
}

// ---- GraphQL helpers ------------------------------------------------------------------------

// The top-level field names of a query (aliases resolved to the field after the colon).
function rootFields(query) {
  const q = String(query || "").replace(/"(?:[^"\\]|\\.)*"/g, '""');
  const start = q.indexOf("{");
  if (start < 0) return [];
  const names = new Set();
  let depth = 0;
  for (let i = start; i < q.length; i++) {
    const c = q[i];
    if (c === "{" || c === "(") depth++;
    else if (c === "}" || c === ")") { depth--; if (depth === 0) break; }
    else if (depth === 1) {
      const m = /^([A-Za-z_][A-Za-z0-9_]*)\s*(?::\s*([A-Za-z_][A-Za-z0-9_]*))?/.exec(q.slice(i));
      if (m) { names.add(m[2] || m[1]); i += m[0].length - 1; }
    }
  }
  return [...names].filter((n) => !n.startsWith("__"));
}


function productOf(field) {
  const f = field.toLowerCase();
  if (/^(itbench|itom)_clusters/.test(f)) return "Kubernetes";
  if (/^itbench_incidents/.test(f)) return "ServiceNow";
  if (/^itbench_/.test(f)) return "Instana";
  const p = f.replace(/^itom_/, "").split("_")[0];
  return { concert: "Concert", instana: "Instana", turbo: "Turbonomic", apptio: "Apptio", wxo: "watsonx Orchestrate" }[p] || "Other";
}


function fieldChip(field) {
  return `<span class="chip"><i style="background:${COLORS.data}"></i>${esc(field)}</span>`;
}

function countRecords(data) {
  let n = 0;
  for (const v of Object.values(data || {})) {
    if (Array.isArray(v)) n += v.length;
    else if (v && typeof v === "object") {
      const inner = v.edges || v.items || v.applications || v.vulnerabilities || v.results;
      n += Array.isArray(inner) ? inner.length : 1;
    } else if (v != null) n += 1;
  }
  return n;
}

// ---- agent-flow graph -----------------------------------------------------------------------

class FlowGraph {
  constructor(el) {
    this.nodes = new vis.DataSet();
    this.edges = new vis.DataSet();
    this.network = new vis.Network(el, { nodes: this.nodes, edges: this.edges }, {
      physics: false,
      interaction: { hover: true, dragNodes: true, zoomView: true, tooltipDelay: 150 },
      nodes: { shape: "box", margin: { top: 7, bottom: 7, left: 10, right: 10 }, borderWidth: 1.5,
        font: { face: "system-ui, -apple-system, Segoe UI, Roboto, sans-serif", size: 20, color: COLORS.text },
        shapeProperties: { borderRadius: 6 },
        // Keep small labels (the GraphQL field names) visible when the graph is zoomed out to fit
        // a narrow panel; vis-network hides labels below 5 px by default.
        scaling: { label: { drawThreshold: 1 } } },
      edges: { arrows: { to: { enabled: true, scaleFactor: 0.55 } }, color: { color: "#b9c0c9" },
        width: 1.2, smooth: { type: "cubicBezier", forceDirection: "horizontal", roundness: 0.45 },
        font: { size: 14, color: COLORS.muted, strokeWidth: 3, strokeColor: "#ffffff", align: "middle" } },
    });
    this.reset();
  }

  base() {
    // Fixed positions: columns left to right, rows spread evenly in each column.
    const X = [-560, -400, -200, 20, 230, 450];
    const rows = (count, i, gap) => (i - (count - 1) / 2) * gap;
    const agentKeys = Object.keys(AGENTS);
    const pos = {
      user: [X[0], 0], orch: [X[1], 0],
      ...Object.fromEntries(agentKeys.map((k, i) => [`agent:${k}`, [X[2], rows(agentKeys.length, i, 84)]])),
      gql: [X[3], -60], "tool:sampling": [X[3], 150],
      narrator: [X[2], rows(agentKeys.length, agentKeys.length, 84) + 20],
      ...Object.fromEntries(PRODUCTS.map((p, i) => [`product:${p}`, [X[5], rows(PRODUCTS.length, i, 56)]])),
    };
    const n = (id, label, level, { accent, ...extra } = {}) => ({ id, label, level, x: pos[id][0], y: pos[id][1],
      ...this.idle(accent || COLORS.text), ...extra });
    const nodes = [
      n("user", "You", 0, { shape: "ellipse" }),
      n("orch", "Orchestrator", 1, { title: "Chooses an agent for each request" }),
      ...Object.entries(AGENTS).map(([k, a]) => n(`agent:${k}`, a.label, 2, { accent: a.color, title: a.does })),
      n("narrator", NARRATOR.label, 2, { accent: NARRATOR.color, title: NARRATOR.does }),
      n("gql", "GraphQL API", 3, { title: "One GraphQL schema over every product (90 root fields)" }),
      n("tool:sampling", "Trace sampler", 3, { title: "Compares sampling methods on the traces and applies one" }),
      ...PRODUCTS.map((p) => n(`product:${p}`, p, 5, { shape: "ellipse" })),
    ];
    const e = (from, to, extra = {}) => ({ id: `${from}->${to}`, from, to, ...extra });
    const edges = [
      e("user", "orch"),
      e("user", "narrator", { dashes: true }),
      ...Object.keys(AGENTS).map((k) => e("orch", `agent:${k}`)),
      e("agent:GraphQL Query Agent", "gql"),
      e("agent:GraphQL_Schema_Mapping_Agent", "gql", { dashes: true }),
      e("agent:Dashboard_Visualization_Agent", "agent:GraphQL Query Agent", { dashes: true }),
      e("agent:Trace Pruning Agent", "gql", { dashes: true }),
      e("agent:Trace Pruning Agent", "tool:sampling"),
      ...PRODUCTS.map((p) => e("gql", `product:${p}`, { hidden: false })),
    ];
    return { nodes, edges };
  }

  idle(color) {
    return { color: { background: COLORS.bg, border: color === COLORS.text ? COLORS.border : color,
      highlight: { background: COLORS.bg, border: color }, hover: { background: "#f6f7f9", border: color } },
      font: { color: color === COLORS.text ? COLORS.muted : color } };
  }

  lit(color) {
    return { color: { background: color, border: color, highlight: { background: color, border: color },
      hover: { background: color, border: color } }, font: { color: "#ffffff" } };
  }

  reset() {
    const { nodes, edges } = this.base();
    this.nodes.clear(); this.edges.clear();
    this.nodes.add(nodes); this.edges.add(edges);
    this.step = 0;
    this.fieldCount = 0;
    this.fit();
  }

  beginQuestion() {
    this.reset();
    this.light("user", COLORS.text);
    this.light("orch", COLORS.text);
    this.edge("user->orch", COLORS.text, "");
  }

  light(id, color) { if (this.nodes.get(id)) this.nodes.update({ id, ...this.lit(color) }); }

  edge(id, color, label) {
    if (!this.edges.get(id)) return;
    this.edges.update({ id, color: { color, highlight: color, hover: color }, width: 3, label: label || undefined });
  }

  call(agent, n) {
    const a = agentInfo(agent);
    this.light(`agent:${agent}`, a.color);
    this.edge(`orch->agent:${agent}`, a.color, String(n));
  }

  result(agent, fields, failed, viaQueryAgent, mapped = []) {
    const a = agentInfo(agent);
    if (failed) this.nodes.update({ id: `agent:${agent}`, ...this.lit(COLORS.bad) });
    if (mapped.length) {   // a schema mapping: it reads the schema, and links two products' fields
      this.light("gql", COLORS.text);
      this.edge(`agent:${agent}->gql`, a.color, "reads schema");
      for (const p of new Set(mapped.map((t) => productOf(t.replace(/^_+/, ""))))) {
        if (!this.nodes.get(`product:${p}`)) continue;
        this.edge(`gql->product:${p}`, a.color, "");
        this.light(`product:${p}`, a.color);
      }
      return;
    }
    if (agent === "Trace Pruning Agent") {   // it samples the traces it read through the GraphQL API
      this.light("tool:sampling", a.color); this.edge(`agent:${agent}->tool:sampling`, a.color, "samples");
    }
    let from = `agent:${agent}`;
    if (viaQueryAgent && agent !== "GraphQL Query Agent") {
      const q = AGENTS["GraphQL Query Agent"];
      this.edge(`${from}->agent:GraphQL Query Agent`, a.color, "asks for data");
      this.light("agent:GraphQL Query Agent", q.color);
      from = "agent:GraphQL Query Agent";
    }
    if (!fields.length) return;
    this.light("gql", COLORS.text);
    this.edge(`${from}->gql`, agentInfo(from.slice(6)).color);
    this.fieldCount = this.fieldCount || 0;
    for (const f of fields) {
      const p = productOf(f), c = COLORS.data;
      const id = `field:${f}`;
      if (!this.nodes.get(id))
        this.nodes.add({ id, label: f, level: 4, x: 230, y: -60 + 46 * (this.fieldCount++ - 0), font: { face: "ui-monospace, Menlo, monospace", size: 15, color: COLORS.text },
          color: { background: "#ffffff", border: c, highlight: { background: "#ffffff", border: c } },
          borderWidth: 2.5, title: f });
      if (!this.edges.get(`gql->${id}`)) this.edges.add({ id: `gql->${id}`, from: "gql", to: id });
      if (!this.edges.get(`${id}->product:${p}`) && this.nodes.get(`product:${p}`))
        this.edges.add({ id: `${id}->product:${p}`, from: id, to: `product:${p}` });
      this.edge(`gql->${id}`, c);
      this.edge(`${id}->product:${p}`, c, "");
      this.light(`product:${p}`, c);
    }
    this.spreadFields();
    this.fit();
  }

  // Centre the field column on the products it points at.
  spreadFields() {
    const ids = this.nodes.getIds().filter((id) => String(id).startsWith("field:"));
    ids.forEach((id, i) => this.nodes.update({ id, x: 230, y: (i - (ids.length - 1) / 2) * 46 }));
  }

  answer() { this.edge("user->orch", COLORS.text, "answer"); }
  finish() { this.fit(); }
  narrate() { this.light("narrator", NARRATOR.color); this.edge("user->narrator", NARRATOR.color, "listen"); }
  narrated(failed) { if (failed) this.nodes.update({ id: "narrator", ...this.lit(COLORS.bad) }); }
  fit() { setTimeout(() => this.network.fit({ animation: { duration: 300 } }), 30); }
  redraw() { this.network.redraw(); this.fit(); }
}

// ---- data graph -----------------------------------------------------------------------------

const ID_KEYS = ["uuid", "id", "eventId", "incidentId", "key", "number", "sys_id"];
const LABEL_KEYS = ["displayName", "label", "name", "title", "cve", "shortDescription", "short_description"];
const PASS_THROUGH = new Set(["edges", "node", "items", "results", "data"]);
const MAX_NODES = 450;

class DataGraph {
  constructor(el) {
    this.el = el;
    this.nodes = new vis.DataSet();
    this.edges = new vis.DataSet();
    this.props = new Map();
    this.groupColor = new Map();
    this.network = new vis.Network(el, { nodes: this.nodes, edges: this.edges }, {
      physics: { solver: "forceAtlas2Based", forceAtlas2Based: { gravitationalConstant: -45, centralGravity: 0.012,
        springLength: 110, springConstant: 0.06, avoidOverlap: 0.4 }, stabilization: { iterations: 300, fit: true } },
      interaction: { hover: true, tooltipDelay: 150 },
      layout: { randomSeed: 7, improvedLayout: true },
      nodes: { shape: "dot", size: 11, borderWidth: 1.5,
        font: { face: "system-ui, -apple-system, Segoe UI, Roboto, sans-serif", size: 12, color: COLORS.text,
          strokeWidth: 3, strokeColor: "#ffffff" } },
      edges: { arrows: { to: { enabled: true, scaleFactor: 0.45 } }, color: { color: "#c3cad3", highlight: COLORS.primary, hover: COLORS.primary },
        width: 1, smooth: { type: "continuous" }, font: { size: 10, color: COLORS.muted, strokeWidth: 3, strokeColor: "#ffffff" } },
    });
    this.network.on("stabilizationIterationsDone", () => this.network.setOptions({ physics: { enabled: false } }));
    this.network.on("click", (p) => this.inspect(p.nodes[0]));
  }

  get empty() { return this.nodes.length === 0 && !this.chart; }
  showChart(chart) { this.chart = chart; }

  clear() {
    this.nodes.clear(); this.edges.clear(); this.props.clear(); this.groupColor.clear();
    this.chart = null;
    $("#inspector").hidden = true;
  }

  groups() { return [...this.groupColor.entries()]; }

  // What the graph holds, in words and counts, for "Explain this view".
  facts() {
    const nodes = this.nodes.get(), edges = this.edges.get();
    const byKind = {};
    nodes.forEach((n) => { if (n.kind) byKind[n.kind] = (byKind[n.kind] || 0) + 1; });
    const degree = {};
    edges.forEach((e) => { degree[e.from] = (degree[e.from] || 0) + 1; degree[e.to] = (degree[e.to] || 0) + 1; });
    const top = nodes.filter((n) => n.kind).sort((a, b) => (degree[b.id] || 0) - (degree[a.id] || 0))[0];
    const errors = nodes.filter((n) => n.borderWidth === 4).length;
    // The values the records hold, field by field (the commonest few, with counts), so the
    // explanation can name what the records report instead of guessing it.
    const values = {};
    for (const [id, p] of this.props) {
      if (String(id).startsWith("q:")) continue;
      for (const [k, v] of Object.entries(p)) {
        if (k === "type" || v == null || typeof v === "object" || String(v).length > 60) continue;
        const m = (values[`${p.type || "record"} ${k}`] ||= new Map());
        m.set(String(v), (m.get(String(v)) || 0) + 1);
      }
    }
    const fieldFacts = Object.entries(values)
      .filter(([, m]) => m.size > 1 && m.size < nodes.length)   // skip ids and constants
      .slice(0, 8)
      .map(([f, m]) => `${f}: ` + [...m.entries()].sort((a, b) => b[1] - a[1]).slice(0, 6).map(([v, n]) => `${v} (${n})`).join(", ") + ".");
    return [`The graph has ${nodes.length} nodes and ${edges.length} links.`,
      ...Object.entries(byKind).map(([k, n]) => `${n} ${k} records.`),
      ...fieldFacts,
      top ? `The most connected record is ${top.label}, with ${degree[top.id] || 0} links.` : "",
      errors ? `${errors} records have errors.` : ""].filter(Boolean).join("\n");
  }
  hasErrors() { return this.nodes.get().some((n) => n.borderWidth === 4); }

  color(group) {
    if (!this.groupColor.has(group)) this.groupColor.set(group, PALETTE[this.groupColor.size % PALETTE.length]);
    return this.groupColor.get(group);
  }

  add(data) {
    for (const [field, value] of Object.entries(data || {})) {
      const root = `q:${field}`;
      if (!this.nodes.get(root)) {
        this.nodes.add({ id: root, label: field, shape: "box", font: { face: "ui-monospace, Menlo, monospace", size: 12, color: COLORS.text },
          color: { background: "#ffffff", border: COLORS.data }, borderWidth: 2.5, margin: 6, title: field });
        this.props.set(root, { field, product: productOf(field) });
      }
      this.walk(value, root, "", singular(field.replace(/^(itbench|itom)_/, "").replace(/^(turbo|concert|instana)_/, "")));
    }
    this.labelEdges();
    this.sizeByDegree();
    this.network.setOptions({ physics: { enabled: true } });
    this.network.stabilize(200);
  }

  // Records become nodes: one with an id or a name is one node wherever it appears (so shared
  // providers join up); one without, but with values of its own, is a node labelled by its type;
  // a pure wrapper (only nested values) is skipped. Nesting becomes edges.
  walk(value, parent, edgeLabel, group, path = parent) {
    if (this.nodes.length >= MAX_NODES || value == null) return;
    if (Array.isArray(value)) { value.forEach((v, i) => this.walk(v, parent, edgeLabel, group, `${path}[${i}]`)); return; }
    if (typeof value !== "object") return;
    const scalars = Object.entries(value).filter(([, v]) => v == null || typeof v !== "object");
    const idKey = ID_KEYS.find((k) => value[k] != null && typeof value[k] !== "object");
    const labelKey = LABEL_KEYS.find((k) => value[k] != null && typeof value[k] !== "object");
    const g = value.className || value.__typename?.replace(/^[a-z]+_/, "") || group;
    let here = parent;
    if (idKey || labelKey || scalars.length) {
      here = idKey || labelKey ? `e:${value[idKey || labelKey]}` : `p:${path}`;
      const label = String(idKey || labelKey ? value[labelKey || idKey] : g);
      if (!this.nodes.get(here)) {
        const c = this.color(g);
        const bad = value.erroneous === true;   // a record marked as an error gets a red ring
        this.nodes.add({ id: here, label: label.length > 30 ? label.slice(0, 29) + "…" : label, kind: g,
          title: `${g}: ${label}${bad ? " (error)" : ""}`, borderWidth: bad ? 4 : 1,
          color: { background: c, border: bad ? COLORS.bad : c, highlight: { background: c, border: COLORS.text }, hover: { background: c, border: COLORS.text } } });
        this.props.set(here, { type: g, ...Object.fromEntries(scalars) });
      } else {
        Object.assign(this.props.get(here), Object.fromEntries(scalars));
      }
      const eid = `${parent}->${here}:${edgeLabel}`;
      if (parent !== here && !this.edges.get(eid)) this.edges.add({ id: eid, from: parent, to: here, edgeLabel });
    }
    for (const [k, v] of Object.entries(value)) {
      if (v == null || typeof v !== "object") continue;
      const pass = PASS_THROUGH.has(k);
      this.walk(v, here, pass ? edgeLabel : k, pass ? group : singular(k), `${path}.${k}`);
    }
  }

  // Busier records (a service with many endpoints, a host many pods run on) are drawn larger.
  sizeByDegree() {
    const deg = new Map();
    for (const e of this.edges.get()) for (const n of [e.from, e.to]) deg.set(n, (deg.get(n) || 0) + 1);
    this.nodes.update(this.nodes.get().filter((n) => n.shape !== "box")
      .map((n) => ({ id: n.id, size: 8 + Math.min(14, 2 * Math.sqrt(deg.get(n.id) || 1)) })));
  }

  // Edge labels only while there are few enough to read.
  labelEdges() {
    const show = this.edges.length <= 70;
    this.edges.update(this.edges.get().map((e) => ({ id: e.id, label: show && e.edgeLabel && e.edgeLabel.length < 18 ? e.edgeLabel : undefined })));
  }

  // A schema mapping: source fields on one side, the fields they map to on the other.
  addMapping(m) {
    const side = (name) => productOf(String(name).replace(/^_+/, ""));
    const srcGroup = `${side(m.name || "")} field`;
    for (const l of m.links) {
      if (this.nodes.length >= MAX_NODES) break;
      const s = `ms:${l.source}`, t = `mt:${l.table}.${l.target}`;
      const tg = `${side(l.table)} field`;
      for (const [id, label, g] of [[s, shortField(l.source), srcGroup], [t, shortField(l.target), tg]])
        if (!this.nodes.get(id)) {
          const c = this.color(g);
          this.nodes.add({ id, label, kind: g, title: id.slice(3), shape: "box", margin: 5,
            font: { face: "ui-monospace, Menlo, monospace", size: 11, color: "#ffffff" },
            color: { background: c, border: c, highlight: { background: c, border: COLORS.text } } });
          this.props.set(id, { field: id.slice(3), side: g });
        }
      const eid = `${s}->${t}`;
      if (!this.edges.get(eid)) this.edges.add({ id: eid, from: s, to: t, title: l.why, dashes: false });
    }
    this.network.setOptions({ physics: { enabled: true } });
    this.network.stabilize(200);
  }

  inspect(id) {
    const box = $("#inspector");
    if (!id || !this.props.has(id)) { box.hidden = true; return; }
    const node = this.nodes.get(id);
    const rows = Object.entries(this.props.get(id)).slice(0, 40)
      .map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("");
    box.innerHTML = `<h3>${esc(node.label)}</h3><dl>${rows}</dl>`;
    box.hidden = false;
  }

  fit() { if (!this.empty) this.network.fit({ animation: { duration: 300 } }); }
  redraw() { this.network.redraw(); this.fit(); }
}

// The last two parts of a dotted field path, which is enough to read it.
function shortField(f) {
  const parts = String(f || "").split(".");
  return parts.length > 2 ? "…" + parts.slice(-2).join(".") : String(f || "");
}

function singular(word) {
  const w = String(word || "record");
  if (/ies$/.test(w)) return w.slice(0, -3) + "y";
  if (/(ses|xes)$/.test(w)) return w.slice(0, -2);
  if (/s$/.test(w) && !/ss$/.test(w)) return w.slice(0, -1);
  return w;
}

init();

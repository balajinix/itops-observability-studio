// Ask the server a fixed set of queries that between them reach every itbench_*, itom_* and
// recorded root field and every nested field under them, and write the answers to one JSON file.
// Two snapshots taken against different backends must be identical: this is how a change to
// where the data comes from (for example REST to Postgres) is checked to change no answer.
//
//   node scripts/snapshot_answers.mjs http://127.0.0.1:4000/ out.json
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { buildSchema, getNamedType, isObjectType, isEnumType, isNonNullType } from "graphql";

const here = path.dirname(fileURLToPath(import.meta.url));
const [url = "http://127.0.0.1:4000/", out = "answers.json"] = process.argv.slice(2);
const sdl = ["solis.graphql", "itbench.graphql", "itom.graphql"]
  .map((f) => fs.readFileSync(path.join(here, "../schema", f), "utf8")).join("\n");
const schema = buildSchema(sdl);
const RECORDED = fs.existsSync(path.join(here, "../schema/slices/_sources.json"))
  ? Object.entries(JSON.parse(fs.readFileSync(path.join(here, "../schema/slices/_sources.json"), "utf8")))
      .filter(([, s]) => s === "recorded").map(([f]) => f)
  : [];

// A selection of every field down to `depth`, skipping fields whose required arguments we
// can't supply. An enum argument named `kind` is given `kind`.
function selection(type, depth, kind) {
  const t = getNamedType(type);
  if (!isObjectType(t)) return "";
  if (depth === 0) return null;
  const parts = [];
  for (const f of Object.values(t.getFields())) {
    const args = [];
    let ok = true;
    for (const a of f.args) {
      if (!isNonNullType(a.type)) continue;
      const at = getNamedType(a.type);
      if (a.name === "kind" && isEnumType(at)) args.push(`kind: ${kind}`);
      else ok = false;
    }
    if (!ok) continue;
    const sub = selection(f.type, depth - 1, kind);
    if (sub === null) continue;
    const a = args.length ? `(${args.join(", ")})` : "";
    parts.push(sub ? `${f.name}${a} { ${sub} }` : `${f.name}${a}`);
  }
  return parts.length ? parts.join(" ") : null;
}

const q = schema.getQueryType().getFields();
const queries = {};
for (const name of Object.keys(q).sort()) {
  if (name === "itbench_trace") continue;   // needs an id, asked below
  if (!name.startsWith("itbench_") && !name.startsWith("itom_") && !RECORDED.includes(name)) continue;
  const required = q[name].args.filter((a) => isNonNullType(a.type));
  if (required.length) continue;
  for (const kind of name.endsWith("_clusters") ? ["pods", "deployments", "nodes", "services"] : ["pods"]) {
    const sel = selection(q[name].type, name.endsWith("_clusters") ? 3 : 4, kind);
    queries[name.endsWith("_clusters") ? `${name}:${kind}` : name] = `{ ${name}${sel ? ` { ${sel} }` : ""} }`;
  }
}
// Filtered variants, so argument handling is compared too.
Object.assign(queries, {
  "itom_turbo_actions:filtered": `{ itom_turbo_actions(actionType: "RESIZE", first: 5) { uuid actionType severity namespace target { displayName } } }`,
  "itom_turbo_entities:types": `{ itom_turbo_entities(types: ["ContainerPod"], first: 7) { uuid displayName className providers { uuid } consumers { uuid } } }`,
  "itom_concert_cve_findings:filtered": `{ itom_concert_cve_findings(priority: "1", hasFix: true, first: 10) { id cve priority hasFix riskScore applicationName } }`,
  "itom_instana_events:sev": `{ itom_instana_events(minSeverity: 5) { eventId severity state type cluster } }`,
  "itbench_events:sev": `{ itbench_events(minSeverity: 5) { eventId severity state problem cluster } }`,
  "itbench_traces:err": `{ itbench_traces(erroneous: true, first: 5) { id label erroneous } }`,
});

async function ask(query) {
  const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query }) });
  return res.json();
}
const answers = {};
for (const [name, query] of Object.entries(queries)) answers[name] = await ask(query);
// One trace by id, taken from the trace list.
const firstTrace = answers.itbench_traces?.data?.itbench_traces?.[0]?.id;
if (firstTrace) answers["itbench_trace"] = await ask(`{ itbench_trace(id: "${firstTrace}") { ${selection(q.itbench_trace.type, 3, "pods")} } }`);
fs.writeFileSync(out, JSON.stringify(answers, null, 1));
const errors = Object.entries(answers).filter(([, a]) => a.errors);
console.log(`${Object.keys(answers).length} queries, ${errors.length} with errors${errors.length ? ": " + errors.map(([n, a]) => `${n} (${a.errors[0].message})`).join("; ") : ""}`);

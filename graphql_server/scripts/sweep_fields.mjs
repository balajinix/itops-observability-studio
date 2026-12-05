// Ask every root field of the schema for all of its sub-fields (to a fixed depth) and check
// what an agent relies on:
//   1. no GraphQL errors;
//   2. extensions.solisDataSource names the field's source as schema/slices/_sources.json says
//      (recorded, simulated or generated);
//   3. simulated and recorded fields that return a list return a non-empty one;
//   4. asking again gives the same answer (deterministic);
//   5. asking all fields at once, concurrently, gives the same answers as asking one at a time.
// Required arguments get a placeholder of their type; a field whose required arguments can't be
// given one is reported as skipped.
//
//   node scripts/sweep_fields.mjs http://127.0.0.1:4000/ [report.json] [--token T]
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  buildSchema, getNamedType, isObjectType, isEnumType, isNonNullType, isListType, isScalarType,
  isInputObjectType, isInterfaceType, isUnionType,
} from "graphql";

const here = path.dirname(fileURLToPath(import.meta.url));
const argv = process.argv.slice(2);
const tokenAt = argv.indexOf("--token");
const token = tokenAt >= 0 ? argv.splice(tokenAt, 2)[1] : process.env.SOLIS_GRAPHQL_TOKEN || "";
const [url = "http://127.0.0.1:4000/", out] = argv;
const sdl = ["solis.graphql", "itbench.graphql", "itom.graphql"]
  .map((f) => fs.readFileSync(path.join(here, "../schema", f), "utf8")).join("\n");
const schema = buildSchema(sdl);
const SOURCES = JSON.parse(fs.readFileSync(path.join(here, "../schema/slices/_sources.json"), "utf8"));
const DEPTH = 3;
// Answers known to be empty, and why.
const KNOWN_EMPTY = { turbo_entityActions: "its only recording is an empty list" };

// A literal for a required argument of type t, or undefined if we can't make one.
function placeholder(t, name) {
  if (isNonNullType(t)) return placeholder(t.ofType, name);
  if (isListType(t)) { const v = placeholder(t.ofType, name); return v === undefined ? undefined : `[${v}]`; }
  if (isEnumType(t)) return t.getValues()[0]?.name;
  if (isScalarType(t)) {
    switch (t.name) {
      case "Int": return name.match(/first|limit|size|count|top/i) ? "5" : "1";
      case "Float": return "1.0";
      case "Boolean": return "true";
      default: return JSON.stringify(name.match(/id$/i) ? "1" : "x");
    }
  }
  if (isInputObjectType(t)) {
    const parts = [];
    for (const f of Object.values(t.getFields())) {
      if (!isNonNullType(f.type)) continue;
      const v = placeholder(f.type, f.name);
      if (v === undefined) return undefined;
      parts.push(`${f.name}: ${v}`);
    }
    return `{${parts.join(", ")}}`;
  }
  return undefined;
}

function args(field) {
  const parts = [];
  for (const a of field.args) {
    if (!isNonNullType(a.type)) continue;
    const v = placeholder(a.type, a.name);
    if (v === undefined) return null;
    parts.push(`${a.name}: ${v}`);
  }
  return parts.length ? `(${parts.join(", ")})` : "";
}

function selection(type, depth) {
  const t = getNamedType(type);
  if (isUnionType(t) || isInterfaceType(t)) return "__typename";
  if (!isObjectType(t)) return "";
  if (depth === 0) return null;
  const parts = [];
  for (const f of Object.values(t.getFields())) {
    const a = args(f);
    if (a === null) continue;
    const sub = selection(f.type, depth - 1);
    if (sub === null) continue;
    parts.push(sub ? `${f.name}${a} { ${sub} }` : `${f.name}${a}`);
  }
  return parts.length ? parts.join(" ") : null;
}

async function ask(query) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  const t0 = Date.now();
  const res = await fetch(url, { method: "POST", headers, body: JSON.stringify({ query }) });
  const body = await res.json().catch(() => ({ errors: [{ message: `HTTP ${res.status}, not JSON` }] }));
  return { body, ms: Date.now() - t0 };
}

const q = schema.getQueryType().getFields();
const queries = {};
const skipped = [];
for (const name of Object.keys(q).sort()) {
  const a = args(q[name]);
  const sel = selection(q[name].type, DEPTH + 1);
  if (a === null || sel === null) { skipped.push(name); continue; }
  queries[name] = `{ ${name}${a}${sel ? ` { ${sel} }` : ""} }`;
}
// itbench_trace needs a real id: take the first from itbench_traces.
if (queries.itbench_trace) {
  const id = (await ask("{ itbench_traces(first: 1) { id } }")).body.data?.itbench_traces?.[0]?.id;
  if (id) queries.itbench_trace = queries.itbench_trace.replace(/itbench_trace\(id: "[^"]*"\)/, `itbench_trace(id: ${JSON.stringify(id)})`);
}

const stable = (v) => JSON.stringify(v);
// The first path at which two answers differ, to say where an answer is not repeatable.
function firstDiff(a, b, at = "") {
  if (stable(a) === stable(b)) return null;
  if (a && b && typeof a === "object" && typeof b === "object") {
    for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
      const d = firstDiff(a[k], b[k], `${at}.${k}`);
      if (d) return d;
    }
  }
  return `${at || "."}: ${stable(a)?.slice(0, 60)} vs ${stable(b)?.slice(0, 60)}`;
}
const results = {};
for (const [name, query] of Object.entries(queries)) {
  const first = await ask(query);
  const second = await ask(query);
  results[name] = { query, first, second };
}
// All at once.
const concurrent = await Promise.all(Object.values(queries).map((qq) => ask(qq)));
Object.keys(queries).forEach((name, i) => { results[name].concurrent = concurrent[i]; });

const problems = [];
const rows = [];
for (const [name, r] of Object.entries(results)) {
  const expected = SOURCES[name] || "generated";
  const label = r.first.body.extensions?.solisDataSource?.[name];
  const data = r.first.body.data?.[name];
  const issues = [];
  if (r.first.body.errors) issues.push(`errors: ${r.first.body.errors.map((e) => e.message).slice(0, 2).join(" | ")}`);
  if (!label) issues.push("no source label");
  else if (!label.startsWith(expected)) issues.push(`label "${label}", expected "${expected}"`);
  if (expected !== "generated" && (data === null || data === undefined)) issues.push("null answer");
  if (expected !== "generated" && Array.isArray(data) && data.length === 0 && !KNOWN_EMPTY[name]) issues.push("empty list");
  if (stable(r.first.body.data) !== stable(r.second.body.data)) issues.push(`second ask differs at ${firstDiff(r.first.body.data, r.second.body.data)}`);
  if (stable(r.first.body.data) !== stable(r.concurrent.body.data)) issues.push(`differs when asked concurrently at ${firstDiff(r.first.body.data, r.concurrent.body.data)}`);
  if (r.concurrent.body.errors && !r.first.body.errors) issues.push("errors only when concurrent");
  rows.push({ name, expected, label, size: Array.isArray(data) ? data.length : data == null ? 0 : 1,
    ms: r.first.ms, issues });
  if (issues.length) problems.push(`${name}: ${issues.join("; ")}`);
}

const by = (k) => rows.reduce((m, r) => ({ ...m, [r[k]]: (m[r[k]] || 0) + 1 }), {});
console.log(`${rows.length} root fields asked (${skipped.length} skipped: ${skipped.join(", ") || "none"})`);
console.log(`by source: ${JSON.stringify(by("expected"))}`);
console.log(`slowest: ${rows.sort((a, b) => b.ms - a.ms).slice(0, 3).map((r) => `${r.name} ${r.ms} ms`).join(", ")}`);
console.log(problems.length ? `${problems.length} fields with problems:\n  ${problems.join("\n  ")}` : "no problems");
if (out) fs.writeFileSync(out, JSON.stringify({ rows, skipped, problems }, null, 1));
process.exitCode = problems.length ? 1 : 0;

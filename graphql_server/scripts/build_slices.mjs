// Write one small schema per root Query field, for the GraphQL query agent's prompt.
//
// The agent cannot put the whole combined schema in a prompt, so it retrieves the slices of
// the root fields closest to a question. Each slice is cut from schema/solis.graphql, the
// schema this server validates against, so the model never sees a field the server rejects.
// A slice lists, in order of importance:
//   1. the root field with its arguments (as `type Query { ... }`),
//   2. the input types and enums its arguments need, recursively,
//   3. the output types it returns, breadth first from the root.
// When a slice would exceed the size limit, the remaining output types are named but left
// out, so truncation drops the deepest types rather than the field's own signature.
//
// Usage: node scripts/build_slices.mjs [schemaFile] [outDir] [maxChars]
import fs from "node:fs";
import path from "node:path";
import {
  buildSchema, printType, getNamedType, isInputObjectType, isObjectType, isInterfaceType,
  isUnionType, specifiedScalarTypes,
} from "graphql";

const SCHEMA_FILE = process.argv[2] || "schema/solis.graphql";
const OUT_DIR = process.argv[3] || "schema/slices";
const MAX_CHARS = Number(process.argv[4] || 14000);
const BUILT_IN = new Set(specifiedScalarTypes.map((t) => t.name));

const ITBENCH_FILE = process.env.ITBENCH_SCHEMA_FILE || "schema/itbench.graphql";
const sdl = [fs.readFileSync(SCHEMA_FILE, "utf8")];
const ITOM_FILE = process.env.ITOM_SCHEMA_FILE || "schema/itom.graphql";
for (const f of [ITBENCH_FILE, ITOM_FILE]) if (fs.existsSync(f)) sdl.push(fs.readFileSync(f, "utf8"));
const schema = buildSchema(sdl.join("\n"));
const query = schema.getQueryType();

// Signature of one root field, printed the way it appears in the SDL.
function printRootField(field) {
  const args = field.args.map((a) => {
    const def = a.defaultValue !== undefined ? ` = ${JSON.stringify(a.defaultValue)}` : "";
    return `    ${a.name}: ${a.type}${def}`;
  });
  const sig = args.length ? `(\n${args.join("\n")}\n  )` : "";
  const desc = field.description ? `  "${field.description.replace(/"/g, "'")}"\n` : "";
  return `type Query {\n${desc}  ${field.name}${sig}: ${field.type}\n}`;
}

// Input types (and the enums and scalars inside them) that the arguments need.
function inputClosure(field) {
  const seen = new Set();
  const order = [];
  const visit = (t) => {
    const named = getNamedType(t);
    if (BUILT_IN.has(named.name) || seen.has(named.name)) return;
    seen.add(named.name);
    order.push(named);
    if (isInputObjectType(named)) Object.values(named.getFields()).forEach((f) => visit(f.type));
  };
  field.args.forEach((a) => visit(a.type));
  return order;
}

// Output types reachable from the field's return type, breadth first.
function outputClosure(field, skip) {
  const seen = new Set(skip);
  const order = [];
  const queue = [getNamedType(field.type)];
  while (queue.length) {
    const t = queue.shift();
    if (BUILT_IN.has(t.name) || seen.has(t.name)) continue;
    seen.add(t.name);
    order.push(t);
    if (isObjectType(t) || isInterfaceType(t)) {
      for (const f of Object.values(t.getFields())) {
        queue.push(getNamedType(f.type));
        f.args.forEach((a) => queue.push(getNamedType(a.type)));
      }
    }
    if (isUnionType(t)) t.getTypes().forEach((m) => queue.push(m));
  }
  return order;
}

fs.rmSync(OUT_DIR, { recursive: true, force: true });
fs.mkdirSync(OUT_DIR, { recursive: true });
let truncated = 0;
for (const field of Object.values(query.getFields())) {
  const parts = [printRootField(field)];
  let size = parts[0].length;
  const inputs = inputClosure(field);
  for (const t of inputs) {
    const s = printType(t);
    parts.push(s);
    size += s.length + 2;
  }
  const left = [];
  for (const t of outputClosure(field, inputs.map((t) => t.name))) {
    const s = printType(t);
    if (size + s.length > MAX_CHARS) { left.push(t.name); continue; }
    parts.push(s);
    size += s.length + 2;
  }
  if (left.length) {
    truncated++;
    parts.push(`# Types left out for length: ${left.join(", ")}`);
  }
  fs.writeFileSync(path.join(OUT_DIR, `${field.name}.graphql`), parts.join("\n\n") + "\n");
}
// Where each root field's answers come from, so retrieval can prefer fields backed by data:
// "recorded" (a fixture exists), "simulated" (a datasim estate) or "generated" (mocks only).
const FIXTURES_DIR = process.env.FIXTURES_DIR || "fixtures";
const sources = {};
for (const name of Object.keys(query.getFields()))
  sources[name] = /^(itbench|itom)_/.test(name) ? "simulated"
    : fs.existsSync(path.join(FIXTURES_DIR, `${name}.json`)) ? "recorded" : "generated";
fs.writeFileSync(path.join(OUT_DIR, "_sources.json"), JSON.stringify(sources, null, 1) + "\n");
console.log(`Wrote ${Object.keys(query.getFields()).length} slices to ${OUT_DIR} ` +
  `(${truncated} shortened to ${MAX_CHARS} chars)`);

// Turn GraphQL responses that the old StepZen endpoint returned into one fixture per
// root field, so the Apollo server can answer with recorded data.
//
// Inputs are JSON files shaped {"data": {"<rootField>": ...}}; anything else is skipped.
// Several recordings of the same root field (different queries selected different
// sub-fields) are merged: list items are matched by id/uuid/name/label where present,
// otherwise by position only when the lists are the same length.
//
// Usage: node scripts/build_fixtures.mjs <dir>... (default: ../data/cache/query_cache)
import fs from "node:fs";
import path from "node:path";

const OUT = process.env.FIXTURES_DIR || "fixtures";
const inputs = process.argv.slice(2);
if (!inputs.length) inputs.push("../data/cache/query_cache");

const walk = (p) =>
  fs.statSync(p).isDirectory()
    ? fs.readdirSync(p).flatMap((f) => walk(path.join(p, f)))
    : p.endsWith(".json") ? [p] : [];

const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
const KEYS = ["id", "uuid", "name", "label", "cve"];
const identity = (v) => {
  if (!isObj(v)) return undefined;
  for (const k of KEYS) if (v[k] != null && typeof v[k] !== "object") return `${k}=${v[k]}`;
  return undefined;
};

function merge(a, b) {
  if (a == null) return b;
  if (b == null) return a;
  if (Array.isArray(a) && Array.isArray(b)) {
    const ids = a.map(identity);
    if (ids.every(Boolean) && b.every(identity)) {
      const out = [...a];
      for (const item of b) {
        const i = ids.indexOf(identity(item));
        if (i >= 0) out[i] = merge(out[i], item);
        else { out.push(item); ids.push(identity(item)); }
      }
      return out;
    }
    if (a.length === b.length) return a.map((x, i) => merge(x, b[i]));
    return a.length >= b.length ? a : b;
  }
  if (isObj(a) && isObj(b)) {
    const out = { ...a };
    for (const [k, v] of Object.entries(b)) out[k] = merge(a[k], v);
    return out;
  }
  return a;
}

const fixtures = {};
const counts = {};
let skipped = 0;
for (const file of inputs.flatMap(walk)) {
  let doc;
  try { doc = JSON.parse(fs.readFileSync(file, "utf8")); } catch { skipped++; continue; }
  if (!isObj(doc) || !isObj(doc.data)) { skipped++; continue; }
  for (const [root, value] of Object.entries(doc.data)) {
    if (value == null) continue;
    fixtures[root] = merge(fixtures[root], value);
    counts[root] = (counts[root] || 0) + 1;
  }
}

fs.mkdirSync(OUT, { recursive: true });
for (const [root, value] of Object.entries(fixtures))
  fs.writeFileSync(path.join(OUT, `${root}.json`), JSON.stringify(value, null, 1));
fs.writeFileSync(
  path.join(OUT, "_manifest.json"),
  JSON.stringify({ generatedAt: new Date().toISOString(), inputs, recordings: counts }, null, 2),
);
console.log(`recorded root fields=${Object.keys(fixtures).length} skipped files=${skipped}`);
for (const [r, n] of Object.entries(counts)) console.log(`  ${r}: ${n} recording(s)`);

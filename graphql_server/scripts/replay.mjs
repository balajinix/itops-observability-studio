// Replay the GraphQL queries the query agent generated against StepZen (saved in
// graphql_query_cache.json as {question: {final_graphql, variables}}) against this server,
// and report for each one whether it validated, returned data, and from which source.
//
// Usage: node scripts/replay.mjs <graphql_query_cache.json> [url]
import fs from "node:fs";

const [file, url = "http://127.0.0.1:4000/"] = process.argv.slice(2);
const cache = JSON.parse(fs.readFileSync(file, "utf8"));
const headers = { "content-type": "application/json" };
if (process.env.SOLIS_GRAPHQL_TOKEN) headers.authorization = `apikey ${process.env.SOLIS_GRAPHQL_TOKEN}`;

const tally = { ok: 0, errors: 0, recorded: 0, "recorded, partly generated": 0, generated: 0 };
for (const [question, entry] of Object.entries(cache)) {
  const query = entry?.final_graphql;
  if (!query) continue;
  const res = await fetch(url, {
    method: "POST",
    headers,
    body: JSON.stringify({ query, variables: entry.variables || {} }),
  });
  const body = await res.json();
  const sources = body.extensions?.solisDataSource || {};
  for (const s of Object.values(sources)) tally[s]++;
  if (body.errors?.length) {
    tally.errors++;
    console.log(`ERR  ${question.slice(0, 70)}\n     ${body.errors.map((e) => e.message).join(" | ").slice(0, 300)}`);
  } else {
    tally.ok++;
    console.log(`OK   ${question.slice(0, 70)}  ${JSON.stringify(sources)}`);
  }
}
console.log("\nsummary:", JSON.stringify(tally));

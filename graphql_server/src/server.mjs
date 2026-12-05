// Apollo GraphQL server for the Solis DAL demo. Replaces the deprecated StepZen endpoint
// (solis_demo) with the same schema, served locally.
//
// Data: everything stored lives in the demo database built from dataset/
// (SOLIS_DATA_PG_URL): schema `recorded` holds the real product responses StepZen returned,
// one per root field, and schemas `itbench` and `itom` hold the two simulated estates. A root
// field with a recording answers with it; sub-fields the recording lacks, and root
// fields with no recording, get deterministic generated values. Every response says which
// in `extensions.solisDataSource`: "recorded", "recorded, partly generated" (some values the
// recording lacks were generated), "generated", or "simulated" (the itbench_* and itom_* fields, read
// from the simulated estates' tables), so experiments can report what was real.
//
// Env: PORT (4000), HOST (127.0.0.1), SCHEMA_FILE, ITBENCH_SCHEMA_FILE, ITOM_SCHEMA_FILE,
//      SOLIS_DATA_PG_URL (the demo database; without it the itbench_* and itom_* fields error),
//      RECORDED_PG_SCHEMA (recorded), ITBENCH_PG_SCHEMA (itbench), ITOM_PG_SCHEMA (itom),
//      FIXTURES_DIR (recordings as files, read only when SOLIS_DATA_PG_URL is not set: for tests),
//      SOLIS_GRAPHQL_TOKEN (optional; if set, requests must send it as apikey/Bearer).
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { ApolloServer } from "@apollo/server";
import { startStandaloneServer } from "@apollo/server/standalone";
import { makeExecutableSchema } from "@graphql-tools/schema";
import { addMocksToSchema, createMockStore } from "@graphql-tools/mock";
import { GraphQLError, isEnumType, isScalarType } from "graphql";
import { itbenchResolvers, completeItbenchResolvers, itbenchConfigured } from "./itbench.mjs";
import { itomResolvers, completeItomResolvers, itomConfigured } from "./itom.mjs";
import { query, pgConfigured, schemaName } from "./datasim.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const SCHEMA_FILE = process.env.SCHEMA_FILE || path.join(here, "../schema/solis.graphql");
// The ITBench estate (simulated, from datasim-itbench) extends the schema with itbench_* fields.
const ITBENCH_SCHEMA_FILE = process.env.ITBENCH_SCHEMA_FILE || path.join(here, "../schema/itbench.graphql");
// The ITOM estate (simulated, from datasim-itom) extends it with itom_* fields.
const ITOM_SCHEMA_FILE = process.env.ITOM_SCHEMA_FILE || path.join(here, "../schema/itom.graphql");
const FIXTURES_DIR = process.env.FIXTURES_DIR || path.join(here, "../fixtures");
const PORT = Number(process.env.PORT || 4000);
const HOST = process.env.HOST || "127.0.0.1";
const TOKEN = process.env.SOLIS_GRAPHQL_TOKEN || "";

const typeDefs = [fs.readFileSync(SCHEMA_FILE, "utf8")];
for (const f of [ITBENCH_SCHEMA_FILE, ITOM_SCHEMA_FILE])
  if (fs.existsSync(f)) typeDefs.push(fs.readFileSync(f, "utf8"));

// The recordings: from the demo database, or (with no database configured) from files.
const fixtures = {};
// The database may still be starting (for example right after a reboot), so wait for it for up
// to PG_STARTUP_WAIT_S seconds before giving up with a clear message.
async function loadRecordings() {
  const sql = `SELECT root_field, doc FROM ${schemaName("RECORDED_PG_SCHEMA", "recorded")}.response ORDER BY root_field`;
  const deadline = Date.now() + 1000 * Number(process.env.PG_STARTUP_WAIT_S ?? 60);
  for (let attempt = 1; ; attempt++) {
    try {
      return await query(sql);
    } catch (e) {
      const transient = ["ECONNREFUSED", "ENOTFOUND", "ETIMEDOUT", "57P03"].includes(e.code)
        || /starting up|shutting down|ECONNREFUSED/.test(e.message);
      if (!transient || Date.now() > deadline) {
        console.error(`The demo database could not be read (${e.code || e.message}). `
          + "Check that it is running and that SOLIS_DATA_PG_URL is right.");
        process.exit(1);
      }
      if (attempt === 1) console.warn(`waiting for the demo database (${e.code || e.message})`);
      await new Promise((r) => setTimeout(r, 2000));
    }
  }
}
if (pgConfigured())
  for (const r of await loadRecordings()) fixtures[r.root_field] = r.doc;
else if (fs.existsSync(FIXTURES_DIR))
  for (const f of fs.readdirSync(FIXTURES_DIR))
    if (f.endsWith(".json") && !f.startsWith("_"))
      fixtures[f.slice(0, -5)] = JSON.parse(fs.readFileSync(path.join(FIXTURES_DIR, f), "utf8"));

// Page-size arguments seen across the Concert, Instana and Turbonomic fields.
const LIMIT_ARGS = ["first", "limit", "page_size", "pageSize", "size", "top"];
function applyLimit(value, args) {
  const name = LIMIT_ARGS.find((a) => Number.isInteger(args?.[a]) && args[a] >= 0);
  if (!name) return value;
  const n = args[name];
  if (Array.isArray(value)) return value.slice(0, n);
  if (value && typeof value === "object")
    for (const key of ["edges", "items", "applications", "vulnerabilities", "results"])
      if (Array.isArray(value[key])) return { ...value, [key]: value[key].slice(0, n) };
  return value;
}

const recordedResolvers = { Query: {} };
for (const [field, value] of Object.entries(fixtures))
  recordedResolvers.Query[field] = (_parent, args, ctx) => {
    ctx.sources[field] = "recorded";
    return applyLimit(structuredClone(value), args);
  };

const plain = makeExecutableSchema({ typeDefs });
completeItbenchResolvers(plain);
completeItomResolvers(plain);
const { Query: itbenchQuery, ...itbenchTypes } = itbenchResolvers;
const { Query: itomQuery, ...itomTypes } = itomResolvers;
const base = makeExecutableSchema({
  typeDefs,
  resolvers: { Query: { ...recordedResolvers.Query, ...itbenchQuery, ...itomQuery }, ...itbenchTypes, ...itomTypes },
});
const queryFields = Object.keys(base.getQueryType().getFields());
const unknownFixtures = Object.keys(fixtures).filter((f) => !queryFields.includes(f));
if (unknownFixtures.length) console.warn("fixtures with no matching root field:", unknownFixtures);

// Deterministic generated values: a seeded generator, reset at the start of each request,
// so the same query returns the same answer every time.
let seed = 1;
const rand = () => {
  seed = (seed + 0x6d2b79f5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};
let counter = 0;
const mocks = {
  String: () => `sample-${++counter}`,
  ID: () => `id-${++counter}`,
  Int: () => Math.floor(rand() * 100),
  Float: () => Math.round(rand() * 10000) / 100,
  Boolean: () => rand() < 0.5,
  JSON: () => ({}),
  DateTime: () => new Date(Date.UTC(2025, 0, 1) + Math.floor(rand() * 365) * 86400000).toISOString(),
  Date: () => new Date(Date.UTC(2025, 0, 1) + Math.floor(rand() * 365) * 86400000).toISOString().slice(0, 10),
};
// Every enum and every other custom scalar gets a seeded value too. Left to the mock library,
// enums are picked with Math.random (so answers changed between asks) and a scalar with no
// mock, such as instana_BigInt, is an error.
for (const t of Object.values(base.getTypeMap())) {
  if (t.name.startsWith("__") || t.name in mocks) continue;
  if (isEnumType(t)) {
    const values = t.getValues().map((v) => v.value);
    if (values.length) mocks[t.name] = () => values[Math.floor(rand() * values.length)];
  } else if (isScalarType(t)) {
    const n = t.name.toLowerCase();
    mocks[t.name] =
      /bigint|long|int/.test(n) ? () => Math.floor(rand() * 100000)
      : /float|decimal|number|double/.test(n) ? () => Math.round(rand() * 10000) / 100
      : /date|time/.test(n) ? mocks.DateTime
      : /json|object|map/.test(n) ? () => ({})
      : /bool/.test(n) ? () => rand() < 0.5
      : () => `sample-${++counter}`;
  }
}

// The mock library caches every value it generates, and that cache would outlive the request:
// an answer would then depend on which queries came before it. So each request starts from an
// empty cache and a fresh seed, and such requests take turns (see `turn` below), so that two in
// flight never share the generator.
const store = createMockStore({ schema: base, mocks });
const schema = addMocksToSchema({ schema: base, store, preserveResolvers: true });

// True when every value in a recorded answer comes from the recording. A key the recording
// lacks was filled in by a generator, so that answer is only partly recorded. Lists are
// compared item by item, since a recorded answer is the recording or a prefix of it.
function fullyRecorded(data, recording) {
  if (data === null || typeof data !== "object") return true;
  if (recording === null || typeof recording !== "object") return false;
  if (Array.isArray(data))
    return Array.isArray(recording) && data.every((d, i) => i < recording.length && fullyRecorded(d, recording[i]));
  return Object.entries(data).every(
    ([k, v]) => k === "__typename" || (k in recording && fullyRecorded(v, recording[k])),
  );
}

// Requests that may generate values take turns: each waits for the one before it to send its
// response. A request that never reaches willSendResponse lets the next go after TURN_TIMEOUT_MS.
const TURN_TIMEOUT_MS = 60000;
let last = Promise.resolve();
function turn() {
  let release;
  const mine = new Promise((r) => { release = r; });
  const before = last;
  last = mine;
  const timer = setTimeout(release, TURN_TIMEOUT_MS);
  return before.then(() => () => { clearTimeout(timer); release(); });
}

const sourcePlugin = {
  async requestDidStart() {
    let done = null;
    return {
      // Only a query that may generate values takes a turn: one asking only for itbench_* and
      // itom_* fields reads the estates' tables, so it never waits behind a slow query.
      async didResolveOperation({ operation }) {
        const roots = operation.selectionSet.selections
          .filter((s) => s.kind === "Field" && !s.name.value.startsWith("__"))
          .map((s) => s.name.value);
        if (roots.every((r) => r.startsWith("itbench_") || r.startsWith("itom_"))) return;
        done = await turn();
        seed = 1;
        counter = 0;
        store.reset();
      },
      async willSendResponse({ response, contextValue, operation }) {
        done?.();
        if (response.body.kind !== "single" || !operation) return;
        const roots = operation.selectionSet.selections
          .filter((s) => s.kind === "Field" && !s.name.value.startsWith("__"))
          .map((s) => s.name.value);
        const data = response.body.singleResult.data || {};
        const label = (r) => {
          if (!contextValue.sources[r]) return "generated";
          if (contextValue.sources[r] === "simulated") return "simulated";
          return fullyRecorded(data[r], fixtures[r]) ? "recorded" : "recorded, partly generated";
        };
        const solisDataSource = Object.fromEntries(roots.map((r) => [r, label(r)]));
        response.body.singleResult.extensions = {
          ...response.body.singleResult.extensions,
          solisDataSource,
        };
      },
    };
  },
};

const server = new ApolloServer({
  schema,
  plugins: [sourcePlugin],
  introspection: true,
  includeStacktraceInErrorResponses: false,
});
const { url } = await startStandaloneServer(server, {
  listen: { port: PORT, host: HOST },
  context: async ({ req }) => {
    if (TOKEN) {
      const auth = req.headers.authorization || "";
      const sent = auth.replace(/^(apikey|bearer)\s+/i, "");
      if (sent !== TOKEN)
        throw new GraphQLError("Unauthorized", { extensions: { code: "UNAUTHENTICATED", http: { status: 401 } } });
    }
    return { sources: {} };
  },
});
console.log(
  `Solis GraphQL server ready at ${url} (root fields=${queryFields.length}, recorded=${Object.keys(fixtures).length}, ` +
    `recordings from ${pgConfigured() ? "the demo database" : FIXTURES_DIR}, ` +
    `itbench=${itbenchConfigured() ? "on" : "off"}, itom=${itomConfigured() ? "on" : "off"})`,
);

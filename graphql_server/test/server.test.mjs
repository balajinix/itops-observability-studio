// Starts the server on a spare port and checks its behaviour end to end.
// Run: npm test   (needs schema/solis.graphql and fixtures/ built first: npm run build)
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const PORT = 4099;
const URL = `http://127.0.0.1:${PORT}/`;
let proc;

const gql = async (query, headers = {}) => {
  const res = await fetch(URL, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify({ query }),
  });
  return { status: res.status, body: await res.json() };
};

const start = (env = {}) =>
  new Promise((resolve, reject) => {
    const p = spawn(process.execPath, ["src/server.mjs"], {
      cwd: root,
      env: { ...process.env, PORT: String(PORT), HOST: "127.0.0.1", ...env },
    });
    p.stdout.on("data", (d) => String(d).includes("ready at") && resolve(p));
    p.stderr.on("data", (d) => process.stderr.write(d));
    p.on("exit", (c) => reject(new Error(`server exited ${c}`)));
  });

before(async () => { proc = await start(); });
after(() => proc?.kill());

test("schema exposes every root field from the StepZen solis schema", async () => {
  const { body } = await gql("{ __schema { queryType { fields { name } } } }");
  const names = body.data.__schema.queryType.fields.map((f) => f.name);
  assert.ok(names.length >= 71, `only ${names.length} root fields`);
  for (const n of ["instana_applications", "turbo_marketActions", "concert_cveHighlights", "wxo_threads"])
    assert.ok(names.includes(n), `missing ${n}`);
});

test("a recorded root field returns the recording and says so", async () => {
  const recorded = JSON.parse(fs.readFileSync(path.join(root, "fixtures/turbo_marketActions.json"), "utf8"));
  const { body } = await gql("{ turbo_marketActions { actionType } }");
  assert.equal(body.extensions.solisDataSource.turbo_marketActions, "recorded");
  assert.deepEqual(
    body.data.turbo_marketActions.map((a) => a.actionType),
    recorded.map((a) => a.actionType),
  );
});

test("a page-size argument trims a recorded list", async () => {
  const { body } = await gql("{ turbo_marketActions(limit: 3) { actionType } }");
  assert.equal(body.data.turbo_marketActions.length, 3);
});

test("a field with no recording is generated, labelled, and repeatable", async () => {
  const q = "{ concert_cveHighlights(token: \"x\") { __typename } }";
  const first = await gql(q);
  assert.equal(first.body.errors, undefined);
  assert.equal(first.body.extensions.solisDataSource.concert_cveHighlights, "generated");
  const second = await gql(q);
  assert.deepEqual(second.body.data, first.body.data);
});

test("sub-fields missing from a recording are filled in, not errors", async () => {
  const { body } = await gql(
    `{ instana_applications(first: 2, filter: {timeFrame: {ge: "2025-03-18T00:00:00Z", le: "2025-03-25T23:59:59Z"}}) {
        edges { node { id label entityType } } } }`,
  );
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  const nodes = body.data.instana_applications.edges.map((e) => e.node);
  assert.ok(nodes.length >= 1 && nodes.length <= 2);
  // id and label come from the recording; entityType was never recorded and is generated.
  const recorded = JSON.parse(fs.readFileSync(path.join(root, "fixtures/instana_applications.json"), "utf8"));
  assert.equal(nodes[0].label, recorded.edges[0].node.label);
  assert.ok(nodes[0].entityType, "entityType should be generated, not null");
  assert.equal(body.extensions.solisDataSource.instana_applications, "recorded, partly generated");
});

test("a recorded answer that asks only for recorded fields is labelled recorded", async () => {
  const { body } = await gql(
    `{ instana_applications(first: 2, filter: {timeFrame: {ge: "2025-03-18T00:00:00Z", le: "2025-03-25T23:59:59Z"}}) {
        edges { node { id label } } } }`,
  );
  assert.equal(body.extensions.solisDataSource.instana_applications, "recorded");
});

test("generated enums and custom scalars are seeded: no errors, same answer every time", async () => {
  // resizeAttribute and source are enums the recording lacks; instana_BigInt had no generator.
  const q = `{ turbo_marketActions(limit: 2) { resizeAttribute source }
    instana_entities { totalHits canLoadMore } }`;
  const a = await gql(q);
  const b = await gql(q);
  assert.equal(a.body.errors, undefined, JSON.stringify(a.body.errors));
  assert.deepEqual(a.body.data, b.body.data);
  const many = await Promise.all([1, 2, 3, 4].map(() => gql(q)));
  for (const m of many) assert.deepEqual(m.body.data, a.body.data);
});

test("with the database unreachable, start-up waits, then exits with a clear message", async () => {
  const p = spawn(process.execPath, ["src/server.mjs"], {
    cwd: root,
    env: { ...process.env, PORT: "4098", SOLIS_DATA_PG_URL: "postgresql://x:y@127.0.0.1:5999/solis",
      PG_STARTUP_WAIT_S: "2" },
  });
  let err = "";
  p.stderr.on("data", (d) => { err += d; });
  const t0 = Date.now();
  const code = await new Promise((r) => p.on("exit", r));
  assert.equal(code, 1);
  assert.ok(Date.now() - t0 >= 2000, "gave up before the wait was over");
  assert.match(err, /waiting for the demo database/);
  assert.match(err, /could not be read .* Check that it is running/);
});

test("when SOLIS_GRAPHQL_TOKEN is set, requests without it are refused", async () => {
  proc.kill();
  proc = await start({ SOLIS_GRAPHQL_TOKEN: "s3cret" });
  const denied = await gql("{ __typename }");
  assert.equal(denied.status, 401);
  const allowed = await gql("{ __typename }", { authorization: "apikey s3cret" });
  assert.equal(allowed.status, 200);
});

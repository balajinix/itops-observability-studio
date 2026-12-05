// The itbench_* fields, against a small ITBench estate seeded into a test Postgres in datasim's tables.
// Checks that answers come from the database, are labelled "simulated", follow the links
// between products, and never carry values the schema-wide mocks made up.
import { test as nodeTest, before, after } from "node:test";
import assert from "node:assert/strict";
import { TEST_PG_URL, seedSchema, dropSchema, startServer } from "./pgfixture.mjs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const PORT = 4098;
let proc;

const SERVICES = [
  { id: "s1", label: "checkout", types: ["HTTP"], technologies: [], entityType: "SERVICE" },
  { id: "s2", label: "frontend-proxy", types: ["HTTP"], technologies: [], entityType: "SERVICE" },
];
const ENDPOINTS = [
  { id: "e1", label: "PlaceOrder", serviceId: "s1", type: "UNDEFINED", technology: "", synthetic: false, entityType: "ENDPOINT" },
];
const EVENTS = [
  { eventId: "ev1", type: "issue", state: "open", problem: "RequestErrorRate", severity: 10,
    detail: "errors", start: 1765819407322, end: -1, snapshotId: "sn1", entityType: "INFRASTRUCTURE",
    entityLabel: "cluster-a.k8s.local" },
];
const INCIDENTS = [
  { number: "INC1", sys_id: "sys1", state: "2", priority: "2", u_cluster: "cluster-a.k8s.local",
    short_description: "checkout degraded", correlation_id: "ev1" },
];
const TRACE = { id: "t1", label: "PlaceOrder", startTime: 1765821916230, duration: 2.5, erroneous: true,
  service: { id: "s1", label: "checkout" }, endpoint: { id: "e1", label: "PlaceOrder" } };

const SCHEMA = `test_itbench_${process.pid}`;
const TABLES = {
  instana_service: SERVICES.map((x) => ({ id: x.id, cluster: "cluster-a", label: x.label, doc: x })),
  instana_endpoint: ENDPOINTS.map((x) => ({ id: x.id, cluster: "cluster-a", service_id: x.serviceId, label: x.label, doc: x })),
  instana_snapshot: [{ snapshot_id: "sn1", cluster: "cluster-a", plugin: "kubernetesCluster", label: "cluster-a.k8s.local",
    doc: { snapshot_id: "sn1", plugin: "kubernetesCluster", label: "cluster-a.k8s.local" } }],
  instana_event: EVENTS.map((e) => ({ event_id: e.eventId, cluster: "cluster-a", start_ms: e.start, end_ms: e.end,
    snapshot_id: e.snapshotId, doc: e })),
  servicenow_incident: INCIDENTS.map((i) => ({ sys_id: i.sys_id, number: i.number, doc: i })),
  instana_trace: [{ id: TRACE.id, cluster: "cluster-a", start_time: TRACE.startTime, doc: { ...TRACE, spans: [] } }],
  k8s_cluster: [{ cluster: "cluster-a", domain: "cluster-a.k8s.local", doc: {} }],
  k8s_object: [{ uid: "u1", cluster: "cluster-a", kind: "Pod", api_version: "v1", namespace: "otel-demo", name: "checkout-1",
    doc: { kind: "Pod", api_version: "v1", body: { metadata: { name: "checkout-1", namespace: "otel-demo", uid: "u1" },
      spec: { nodeName: "node-1" }, status: { phase: "Running" } } } }],
};

const gql = async (query) => {
  const res = await fetch(`http://127.0.0.1:${PORT}/`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ query }),
  });
  return res.json();
};

before(async () => {
  if (!TEST_PG_URL) return;
  await seedSchema(SCHEMA, TABLES);
  await seedSchema(`${SCHEMA}_rec`, { response: { columns: ["root_field", "recordings", "doc"], rows: [] } });
  proc = await startServer(root, PORT, { ITBENCH_PG_SCHEMA: SCHEMA, RECORDED_PG_SCHEMA: `${SCHEMA}_rec` });
});
after(async () => {
  proc?.kill();
  if (TEST_PG_URL) { await dropSchema(SCHEMA); await dropSchema(`${SCHEMA}_rec`); }
});
const test = (name, fn) => nodeTest(name, { skip: !TEST_PG_URL && "set TEST_PG_URL to a Postgres the tests may write to" }, fn);

test("services come from the data source and are labelled simulated", async () => {
  const body = await gql(`{ itbench_services(label: "check") { id label endpoints { label } } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itbench_services, [{ id: "s1", label: "checkout", endpoints: [{ label: "PlaceOrder" }] }]);
  assert.equal(body.extensions.solisDataSource.itbench_services, "simulated");
});

test("an incident links to the Instana event it was raised for, and back", async () => {
  const body = await gql(`{ itbench_incidents { number cluster event { problem severity incident { number } } } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itbench_incidents, [
    { number: "INC1", cluster: "cluster-a.k8s.local",
      event: { problem: "RequestErrorRate", severity: 10, incident: { number: "INC1" } } },
  ]);
});

test("an incident's state is given in words and as open or not", async () => {
  const body = await gql(`{ itbench_incidents { state stateLabel isOpen } }`);
  assert.deepEqual(body.data.itbench_incidents, [{ state: "2", stateLabel: "In Progress", isOpen: true }]);
});

test("values the data source lacks are null, never generated", async () => {
  const body = await gql(`{ itbench_incidents { impact category description } itbench_events { end } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itbench_incidents, [{ impact: null, category: null, description: null }]);
  assert.deepEqual(body.data.itbench_events, [{ end: null }]);
});

test("clusters expose their Kubernetes objects and failed traces resolve their service", async () => {
  const body = await gql(`{ itbench_clusters { name objects(kind: pods) { name namespace nodeName phase } }
    itbench_traces(erroneous: true) { id durationMs service { label } } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itbench_clusters[0].objects, [
    { name: "checkout-1", namespace: "otel-demo", nodeName: "node-1", phase: "Running" },
  ]);
  assert.deepEqual(body.data.itbench_traces, [{ id: "t1", durationMs: 2.5, service: { label: "checkout" } }]);
});

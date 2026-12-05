// The itom_* fields, against a small ITOM estate seeded into a test Postgres in datasim's tables.
// Checks that answers come from the database, are labelled "simulated", keep the products'
// orders, join across products, and never carry values the mocks made up.
import { test as nodeTest, before, after } from "node:test";
import assert from "node:assert/strict";
import { TEST_PG_URL, seedSchema, dropSchema, startServer } from "./pgfixture.mjs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const PORT = 4096;
let proc;

const pod = { uuid: "p1", displayName: "robot-shop/web-1", className: "ContainerPod", state: "ACTIVE",
  severity: "MAJOR", discoveredBy: { displayName: "Kubernetes-k3s-main" } };
const vm = { uuid: "v1", displayName: "db-vm-01.itom-lab.example.com", className: "VirtualMachine" };
const ACTIONS = [
  { uuid: "a1", actionType: "RESIZE", actionState: "READY", details: "Resize web",
    risk: { category: "Performance Assurance", severity: "CRITICAL", description: "VCPU congestion" },
    target: { uuid: "c1", displayName: "robot-shop/web-1/web", className: "Container" } },
  { uuid: "a2", actionType: "SUSPEND", actionState: "READY", details: "Suspend VM",
    risk: { category: "Efficiency Improvement", severity: "MINOR" },
    stats: [{ name: "costPrice", value: 0.5, filters: [{ type: "savingsType", value: "savings" }] }],
    target: vm },
];
const APP = { id: "app1", name: "robot-shop", version: "2.2.0", status: "active", criticality: 1 };
const VERSIONS = [
  { id: "r1", version: "2.1.0", latest: false, business_units: { name: "Retail-Digital" }, revenue: 4200000 },
  { id: "r2", version: "2.2.0", latest: true, business_units: { name: "Retail-Digital" }, revenue: 4200000 },
];
const FINDINGS = [
  { id: "f1", cve: "CVE-2021-44228", priority: "Priority 1", risk_score: 9.1, has_fix: true,
    application_name: "robot-shop", version: "2.2.0", scan_object_id: "registry/robot-shop/web", scan_date: 1789387200 },
  { id: "f2", cve: "CVE-2020-0001", priority: "Priority 3", risk_score: 2.0, has_fix: false,
    application_name: "robot-shop", version: "2.2.0", scan_object_id: "registry/robot-shop/cart" },
];

const SCHEMA = `test_itom_${process.pid}`;
const TABLES = {
  turbo_action: ACTIONS.map((a) => ({ uuid: a.uuid, target_uuid: a.target.uuid, action_type: a.actionType, doc: a })),
  turbo_entity: [pod, vm].map((e) => ({ uuid: e.uuid, class_name: e.className, display_name: e.displayName, doc: e })),
  turbo_supply_edge: [{ id: "edge1", doc: { id: "edge1", consumer: "p1", provider: "v1" } }],
  concert_application: [{ id: APP.id, name: APP.name, doc: APP }],
  concert_version: VERSIONS.map((v, i) => ({ id: v.id, application_id: "app1",
    doc: { ...v, application_id: "app1", created_on: 1789000000 + i } })),
  concert_cve_finding: FINDINGS.map((f) => ({ id: f.id, doc: { ...f, _: { application_id: "app1", version_id: "r2" } } })),
  concert_exposure: [{ id: "none", doc: { id: "none", _: { version_id: "other" } } }],
  concert_action: [{ id: "x1", application_name: "robot-shop", doc: { id: "x1", application_name: "robot-shop",
    action_subtype: "image_rebuild", status: "created", action_details: "{\"description\": \"Rebuild web\"}",
    target_component_metadata: { image_name: "registry/robot-shop/web", image_tag: "2.2.0" } } }],
  concert_posture: [{ id: "none", doc: { id: "none", app_name: "other" } }],
  concert_certificate: [{ id: "none", doc: { id: "none" } }],
  instana_application: [{ id: "none", doc: { id: "none", label: "none" } }],
  instana_slo: [{ id: "none", doc: { id: "none" } }],
  k8s_cluster: [{ cluster: "k3s-main", domain: "k3s-main", doc: {} }],
};

const gql = async (query) => (await fetch(`http://127.0.0.1:${PORT}/`, {
  method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ query }),
})).json();

before(async () => {
  if (!TEST_PG_URL) return;
  await seedSchema(SCHEMA, TABLES);
  await seedSchema(`${SCHEMA}_rec`, { response: { columns: ["root_field", "recordings", "doc"], rows: [] } });
  proc = await startServer(root, PORT, { ITOM_PG_SCHEMA: SCHEMA, RECORDED_PG_SCHEMA: `${SCHEMA}_rec` });
});
after(async () => {
  proc?.kill();
  if (TEST_PG_URL) { await dropSchema(SCHEMA); await dropSchema(`${SCHEMA}_rec`); }
});
const test = (name, fn) => nodeTest(name, { skip: !TEST_PG_URL && "set TEST_PG_URL to a Postgres the tests may write to" }, fn);

test("Turbonomic actions come highest severity first and are labelled simulated", async () => {
  const body = await gql(`{ itom_turbo_actions { uuid actionType severity reason namespace savingsPerHour target { displayName } } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itom_turbo_actions, [
    { uuid: "a1", actionType: "RESIZE", severity: "CRITICAL", reason: "VCPU congestion", namespace: "robot-shop",
      savingsPerHour: null, target: { displayName: "robot-shop/web-1/web" } },
    { uuid: "a2", actionType: "SUSPEND", severity: "MINOR", reason: null, namespace: null,
      savingsPerHour: 0.5, target: { displayName: "db-vm-01.itom-lab.example.com" } },
  ]);
  assert.equal(body.extensions.solisDataSource.itom_turbo_actions, "simulated");
});

test("a Turbonomic entity reads its providers from the supply chain", async () => {
  const body = await gql(`{ itom_turbo_entities(types: ["ContainerPod"]) { displayName discoveredBy providers { displayName } actions { uuid } } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itom_turbo_entities, [{ displayName: "robot-shop/web-1", discoveredBy: "Kubernetes-k3s-main",
    providers: [{ displayName: "db-vm-01.itom-lab.example.com" }], actions: [] }]);
});

test("CVE findings come from the latest version and filter by priority", async () => {
  const body = await gql(`{ itom_concert_cve_findings(priority: "Priority 1") { cve version image scanDate } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itom_concert_cve_findings, [{ cve: "CVE-2021-44228", version: "2.2.0",
    image: "registry/robot-shop/web", scanDate: "2026-09-14T12:00:00.000Z" }]);
});

test("an application carries its versions, findings and Concert actions", async () => {
  const body = await gql(`{ itom_concert_applications { name versions { version businessUnit } cveFindings(hasFix: false) { cve }
    actions { subtype description image } } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itom_concert_applications, [{ name: "robot-shop",
    versions: [{ version: "2.2.0", businessUnit: "Retail-Digital" }, { version: "2.1.0", businessUnit: "Retail-Digital" }],
    cveFindings: [{ cve: "CVE-2020-0001" }],
    actions: [{ subtype: "image_rebuild", description: "Rebuild web", image: "registry/robot-shop/web" }] }]);
});

test("values the data source lacks are null, never generated", async () => {
  const body = await gql(`{ itom_turbo_actions(actionType: "RESIZE") { actionMode createTime }
    itom_concert_applications { description totalVersions } }`);
  assert.equal(body.errors, undefined, JSON.stringify(body.errors));
  assert.deepEqual(body.data.itom_turbo_actions, [{ actionMode: null, createTime: null }]);
  assert.deepEqual(body.data.itom_concert_applications, [{ description: null, totalVersions: null }]);
});

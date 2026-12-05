// What the itbench_* and itom_* resolvers share: the demo database (built from dataset/), a
// cache for its small collections, each estate's Kubernetes objects, and the helpers that keep
// schema-wide mocks out of simulated answers.
//
// The database holds one schema per simulated estate (itbench, itom), each with datasim's
// tables: one row per product record, the record itself in `doc`. The resolvers read those
// rows with SQL and shape them as the products' APIs would, so the GraphQL answers are the
// same ones the estates' REST APIs used to give.
import pg from "pg";
import { GraphQLError } from "graphql";

const PG_URL = process.env.SOLIS_DATA_PG_URL || "";
const CACHE_MS = Number(process.env.DATASIM_CACHE_MS || 300000);
let pool = null;

export const pgConfigured = () => Boolean(PG_URL);

// Rows of one query against the demo database.
export async function query(sql, params = []) {
  if (!PG_URL) throw new GraphQLError("The demo database is not configured (set SOLIS_DATA_PG_URL).");
  pool ||= new pg.Pool({ connectionString: PG_URL, max: Number(process.env.SOLIS_DATA_PG_POOL || 8) });
  return (await pool.query(sql, params)).rows;
}
export const docs = async (sql, params) => (await query(sql, params)).map((r) => r.doc);

// A schema name from the environment, checked so it can be put into SQL text.
export function schemaName(envVar, fallback) {
  const s = process.env[envVar] || fallback;
  if (!/^[a-z_][a-z0-9_]*$/.test(s)) throw new Error(`${envVar} must be a plain schema name, got ${s}`);
  return s;
}

// A record as the product serves it: without the estate's bookkeeping (`_`) and any `drop` keys.
export const clean = (doc, ...drop) =>
  Object.fromEntries(Object.entries(doc).filter(([k]) => k !== "_" && !drop.includes(k)));

export const iso = (ms) => (typeof ms === "number" && ms > 0 ? new Date(ms).toISOString() : null);
// Concert gives times in seconds since the epoch.
export const isoSeconds = (s) => (typeof s === "number" && s > 0 ? new Date(s * 1000).toISOString() : null);
export const has = (value, filter) =>
  !filter || String(value ?? "").toLowerCase().includes(String(filter).toLowerCase());
export const take = (list, first) => (Number.isInteger(first) && first >= 0 ? list.slice(0, first) : list);
// Python's string order (byte order), which datasim sorts by.
export const byteCmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

const cache = new Map();
export function cached(key, load) {
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < CACHE_MS) return hit.value;
  const value = load().catch((e) => { cache.delete(key); throw e; });
  cache.set(key, { at: Date.now(), value });
  return value;
}

// The Kubernetes resource names the schema's kind enum uses, and the kinds datasim stores.
const K8S_KINDS = {
  namespaces: "Namespace", nodes: "Node", pods: "Pod", services: "Service", endpoints: "Endpoints",
  configmaps: "ConfigMap", serviceaccounts: "ServiceAccount", persistentvolumeclaims: "PersistentVolumeClaim",
  persistentvolumes: "PersistentVolume", deployments: "Deployment", replicasets: "ReplicaSet",
  statefulsets: "StatefulSet", daemonsets: "DaemonSet", jobs: "Job",
};
// A Secret's values are a captured cluster's credentials: never served (as datasim's API).
const LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration";
function k8sBody(doc) {
  const body = { apiVersion: doc.api_version || "v1", kind: doc.kind, ...doc.body };
  if (body.kind === "Secret") {
    delete body.data; delete body.stringData;
    const md = { ...(body.metadata || {}) };
    if (md.annotations) md.annotations = Object.fromEntries(Object.entries(md.annotations).filter(([k]) => k !== LAST_APPLIED));
    body.metadata = md;
  }
  return body;
}

// The estate's clusters, named as Instana names them (their domain).
export const clusters = (schema) => cached(`${schema}:clusters`, async () =>
  (await query(`SELECT domain FROM ${schema}.k8s_cluster ORDER BY domain COLLATE "C"`)).map((r) => ({ name: r.domain })));

// One cluster's objects of a kind, in datasim's order (namespace, name, uid).
export async function k8sObjects(schema, cluster, kind, { namespace, name, first = 100 }) {
  const rows = await docs(
    `SELECT o.doc FROM ${schema}.k8s_object o JOIN ${schema}.k8s_cluster c ON c.cluster = o.cluster
      WHERE c.domain = $1 AND o.kind = $2
      ORDER BY o.namespace COLLATE "C", o.name COLLATE "C", o.uid COLLATE "C"`, [cluster, K8S_KINDS[kind] || kind]);
  const out = [];
  for (const d of rows) {
    const obj = toObject(k8sBody(d));
    if (namespace && obj.namespace !== namespace) continue;
    if (!has(obj.name, name)) continue;
    out.push(obj);
    if (out.length >= first) break;
  }
  return out;
}

function toObject(o) {
  const owner = (o.metadata?.ownerReferences || [])[0] || {};
  return {
    kind: o.kind, name: o.metadata?.name, namespace: o.metadata?.namespace, uid: o.metadata?.uid,
    labels: o.metadata?.labels || {}, nodeName: o.spec?.nodeName ?? null, phase: o.status?.phase ?? null,
    ownerKind: owner.kind ?? null, ownerName: owner.name ?? null, spec: o.spec ?? null, status: o.status ?? null,
  };
}

// Instana's shapes, as datasim's estate API serves them (datasim/itbench/api/shapes.py).
const HTTP_METHODS = new Set(["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]);
export const instanaService = (d) => ({
  id: d.id, label: d.label, types: d.types || ["HTTP"], technologies: d.technologies || [],
  entityType: "SERVICE", snapshotIds: [],
});
export const instanaEndpoint = (d) => ({
  id: d.id, label: d.label, serviceId: d.serviceId,
  type: d.type || (HTTP_METHODS.has(d.label.split(" ", 1)[0].toUpperCase()) ? "HTTP" : "UNDEFINED"),
  technology: "", technologies: d.technologies || [], synthetic: false, isSynthetic: false, entityType: "ENDPOINT",
});
// Services in datasim's order: cluster, label, id.
export const services = (schema) => cached(`${schema}:services`, async () =>
  docs(`SELECT doc FROM ${schema}.instana_service ORDER BY cluster COLLATE "C", label COLLATE "C", id COLLATE "C"`));
// Events, each naming the label of the snapshot it was raised on.
export const events = (schema) => cached(`${schema}:events`, async () => {
  const rows = await query(
    `SELECT e.doc, s.label AS on_label FROM ${schema}.instana_event e
       LEFT JOIN ${schema}.instana_snapshot s ON s.snapshot_id = e.snapshot_id
      ORDER BY e.start_ms, e.event_id COLLATE "C"`);
  return rows.map(({ doc: d, on_label }) => {
    const out = {};
    for (const k of ["eventId", "type", "state", "problem", "severity", "detail", "start", "end", "snapshotId"]) out[k] = d[k];
    out.entityType = d.entityType || "INFRASTRUCTURE";
    out.entityLabel = on_label || d.entityLabel || "";
    for (const k of ["serviceId", "applicationId"]) if (d[k]) out[k] = d[k];
    out._doc = d;   // the stored record, for fields the product's event leaves out
    return out;
  });
});

// A root-field resolver that marks its answer "simulated" in ctx.sources, which the source
// plugin in server.mjs turns into extensions.solisDataSource.
export const simulatedRoot = (name, fn) => async (parent, args, ctx, info) => {
  ctx.sources[name] = "simulated";
  return fn(args, ctx, info);
};

// Every field of a `prefix`* object type that has no resolver reads its own property and
// returns null when the record lacks it. Without this, the schema-wide mocks would fill
// missing values with generated ones, and a "simulated" answer would carry made-up data.
export function completeResolvers(schema, prefix, resolvers) {
  for (const [name, type] of Object.entries(schema.getTypeMap())) {
    if (!name.startsWith(prefix) || !type.getFields) continue;
    if (type.constructor.name !== "GraphQLObjectType") continue;
    resolvers[name] ||= {};
    for (const field of Object.keys(type.getFields()))
      resolvers[name][field] ||= (parent) => parent?.[field] ?? null;
  }
  return resolvers;
}

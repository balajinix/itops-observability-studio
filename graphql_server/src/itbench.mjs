// Resolvers for the itbench_* fields (schema/itbench.graphql), read from the demo database.
//
// The ITBench estate (ITBench incident cases taken apart into the records Kubernetes, Instana
// and ServiceNow would hold) is schema ITBENCH_PG_SCHEMA (itbench) of the database at
// SOLIS_DATA_PG_URL, built by dataset/postgres/build_db.sh. The estate is static, so
// the small collections (services, endpoints, events, incidents, snapshots, clusters) are read
// once and cached for CACHE_MS. Traces (tens of thousands) and Kubernetes objects are read on
// demand.
//
// Every resolver here marks its root field "simulated" in ctx.sources, which the source
// plugin in server.mjs turns into extensions.solisDataSource.
import { query, docs, schemaName, cached, iso, has, take, simulatedRoot as root, completeResolvers, pgConfigured,
  clusters as estateClusters, k8sObjects as estateObjects, instanaService, instanaEndpoint,
  services as estateServices, events as estateEvents } from "./datasim.mjs";

const TRACE_SCAN = Number(process.env.DATASIM_TRACE_SCAN || 2000);
const TRACE_PAGE = 500;
const S = schemaName("ITBENCH_PG_SCHEMA", "itbench");
export const itbenchConfigured = pgConfigured;

const services = async () => (await estateServices(S)).map(instanaService);
const endpoints = () => cached(`${S}:endpoints`, async () => (await docs(
  `SELECT doc FROM ${S}.instana_endpoint ORDER BY cluster COLLATE "C", service_id COLLATE "C", label COLLATE "C", id COLLATE "C"`))
  .map(instanaEndpoint));
const snapshots = () => cached(`${S}:snapshots`, async () => (await docs(
  `SELECT doc FROM ${S}.instana_snapshot ORDER BY snapshot_id COLLATE "C"`)).map((d) => {
  const host = d.host || "";
  return { snapshotId: d.snapshot_id, plugin: d.plugin, label: d.label, host,
    entityId: { pluginId: d.plugin, host, steadyId: d.uid || d.snapshot_id }, tags: d.tags || [] };
}));
const events = async () => (await estateEvents(S)).map(toEvent);
const incidents = () => cached(`${S}:incidents`, async () =>
  (await docs(`SELECT doc FROM ${S}.servicenow_incident ORDER BY number COLLATE "C"`)).map(toIncident));
const clusters = () => estateClusters(S);
const k8sObjects = (cluster, kind, args) => estateObjects(S, cluster, kind, args);
// A trace as Instana's trace list names it, and its calls.
const traceItem = (d) => ({ id: d.id, label: d.label, startTime: d.startTime, duration: d.duration,
  erroneous: d.erroneous, service: d.service ?? null, endpoint: d.endpoint ?? null });
const traceCalls = (d) => (d.spans || []).map((s) => ({
  id: s.id, parentId: s.parentId || null, kind: s.kind ?? "", start: s.start, duration: s.duration,
  erroneous: s.erroneous, destination: { service: s.service, endpoint: s.endpoint }, podUid: s.podUid ?? "" }));
async function traceById(id) {
  const [d] = await docs(`SELECT doc FROM ${S}.instana_trace WHERE id = $1`, [id]);
  return d ? { ...traceItem(d), items: traceCalls(d) } : null;
}

function toEvent(e) {
  return {
    ...e, start: iso(e.start), end: iso(e.end),
    cluster: /\.k8s\.local$/.test(e.entityLabel || "") ? e.entityLabel : null,
  };
}
// ServiceNow's incident state codes.
const INCIDENT_STATES = { 1: "New", 2: "In Progress", 3: "On Hold", 6: "Resolved", 7: "Closed", 8: "Canceled" };
function toIncident(i) {
  const stateLabel = INCIDENT_STATES[i.state] ?? null;
  return {
    number: i.number, sysId: i.sys_id, state: i.state, stateLabel,
    isOpen: stateLabel ? !["Resolved", "Closed", "Canceled"].includes(stateLabel) : null, impact: i.impact, urgency: i.urgency,
    priority: i.priority, category: i.category, openedAt: i.opened_at, cluster: i.u_cluster,
    shortDescription: i.short_description, description: i.description, correlationId: i.correlation_id,
  };
}
function toTrace(t) {
  return {
    id: t.id, label: t.label, startTime: iso(t.startTime), durationMs: t.duration,
    erroneous: t.erroneous, serviceRef: t.service, endpointRef: t.endpoint, callsRaw: t.items,
  };
}
// The most recent traces, newest first, scanning at most TRACE_SCAN of them for a filter.
async function recentTraces({ serviceLabel, serviceId, erroneous, first = 20 }) {
  const out = [];
  for (let offset = 0; offset < TRACE_SCAN && out.length < first; offset += TRACE_PAGE) {
    const page = await docs(`SELECT doc - 'spans' AS doc FROM ${S}.instana_trace
      ORDER BY start_time DESC, id COLLATE "C" DESC LIMIT $1 OFFSET $2`, [TRACE_PAGE, offset]);
    for (const trace of page.map(traceItem)) {
      if (serviceId && trace.service?.id !== serviceId) continue;
      if (!has(trace.service?.label, serviceLabel)) continue;
      if (typeof erroneous === "boolean" && trace.erroneous !== erroneous) continue;
      out.push(toTrace(trace));
      if (out.length >= first) break;
    }
    if (page.length < TRACE_PAGE) break;
  }
  return out;
}

const serviceById = async (id) => (await services()).find((s) => s.id === id) || null;
const endpointById = async (id) => (await endpoints()).find((e) => e.id === id) || null;

export const itbenchResolvers = {
  Query: {
    itbench_services: root("itbench_services", async ({ label, first }) =>
      take((await services()).filter((s) => has(s.label, label)), first)),
    itbench_endpoints: root("itbench_endpoints", async ({ serviceId, serviceLabel, label, first }) => {
      const svc = serviceLabel ? new Set((await services()).filter((s) => has(s.label, serviceLabel)).map((s) => s.id)) : null;
      return take((await endpoints()).filter((e) =>
        (!serviceId || e.serviceId === serviceId) && (!svc || svc.has(e.serviceId)) && has(e.label, label)), first);
    }),
    itbench_events: root("itbench_events", async ({ cluster, minSeverity, state, problem, first }) =>
      take((await events()).filter((e) => has(e.cluster, cluster) &&
        (!Number.isInteger(minSeverity) || e.severity >= minSeverity) && has(e.state, state) &&
        has(e.problem, problem)), first)),
    itbench_incidents: root("itbench_incidents", async ({ cluster, first }) =>
      take((await incidents()).filter((i) => has(i.cluster, cluster)), first)),
    itbench_snapshots: root("itbench_snapshots", async ({ plugin, label, first }) =>
      take((await snapshots()).filter((s) => has(s.plugin, plugin) && has(s.label, label)), first)),
    itbench_traces: root("itbench_traces", (args) => recentTraces(args)),
    itbench_trace: root("itbench_trace", async ({ id }) => {
      const t = await traceById(id);
      return t ? toTrace(t) : null;
    }),
    itbench_clusters: root("itbench_clusters", async ({ name }) =>
      (await clusters()).filter((c) => has(c.name, name))),
  },
  itbench_Service: {
    endpoints: async (s, { first }) => take((await endpoints()).filter((e) => e.serviceId === s.id), first),
    traces: (s, { erroneous, first }) => recentTraces({ serviceId: s.id, erroneous, first }),
  },
  itbench_Endpoint: {
    service: (e) => serviceById(e.serviceId),
  },
  itbench_Event: {
    incident: async (e) => (await incidents()).find((i) => i.correlationId === e.eventId) || null,
  },
  itbench_Incident: {
    event: async (i) => (await events()).find((e) => e.eventId === i.correlationId) || null,
  },
  itbench_Trace: {
    service: (t) => (t.serviceRef ? serviceById(t.serviceRef.id) : null),
    endpoint: (t) => (t.endpointRef ? endpointById(t.endpointRef.id) : null),
    calls: async (t) => {
      const raw = t.callsRaw ?? (await traceById(t.id))?.items;
      return (raw || []).map((c) => ({
        id: c.id, parentId: c.parentId, kind: c.kind, start: iso(c.start), durationMs: c.duration,
        erroneous: c.erroneous, podUid: c.podUid ?? null,
        serviceRef: c.destination?.service, endpointRef: c.destination?.endpoint,
      }));
    },
  },
  itbench_Call: {
    service: (c) => (c.serviceRef ? serviceById(c.serviceRef.id) : null),
    endpoint: (c) => (c.endpointRef ? endpointById(c.endpointRef.id) : null),
  },
  itbench_Cluster: {
    incidents: async (c) => (await incidents()).filter((i) => i.cluster === c.name),
    events: async (c, { minSeverity, state }) => (await events()).filter((e) => e.cluster === c.name &&
      (!Number.isInteger(minSeverity) || e.severity >= minSeverity) && has(e.state, state)),
    objects: (c, args) => k8sObjects(c.name, args.kind, args),
  },
};

// Fields with no resolver above read their own property, never a generated value.
export const completeItbenchResolvers = (schema) => completeResolvers(schema, "itbench_", itbenchResolvers);

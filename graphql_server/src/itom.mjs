// Resolvers for the itom_* fields (schema/itom.graphql), read from the demo database.
//
// The ITOM estate (a generated, seeded world as Turbonomic, Concert, Instana and Kubernetes
// hold it) is schema ITOM_PG_SCHEMA (itom) of the database at SOLIS_DATA_PG_URL, built by
// dataset/postgres/build_db.sh. The estate is static and small, so each collection
// is read whole once and cached.
//
// Every root field here marks its answer "simulated".
import { docs, schemaName, cached, clean, iso, isoSeconds, has, take, byteCmp, simulatedRoot as root,
  completeResolvers, pgConfigured, clusters as estateClusters, k8sObjects as estateObjects, instanaService,
  services as estateServices, events as estateEvents } from "./datasim.mjs";

const S = schemaName("ITOM_PG_SCHEMA", "itom");
export const itomConfigured = pgConfigured;

// One of the estate's tables, every record in key order (as datasim's estate API reads them).
const KEYS = { turbo_entity: "uuid", turbo_supply_edge: "id", turbo_action: "uuid" };
const table = (name) => cached(`${S}:${name}`, () =>
  docs(`SELECT doc FROM ${S}.${name} ORDER BY ${KEYS[name] || "id"} COLLATE "C"`));
// Rows of a table belonging to a version or application (the estate's bookkeeping, `_`).
const rowsFor = async (name, key, value) => (await table(name)).filter((r) => r._?.[key] === value);

const parseJson = (s) => { try { return typeof s === "string" ? JSON.parse(s) : s || {}; } catch { return {}; } };

function toEntity(e) {
  return {
    uuid: e.uuid, displayName: e.displayName, className: e.className, state: e.state ?? null,
    severity: e.severity ?? null, environmentType: e.environmentType ?? null, priceIndex: e.priceIndex ?? null,
    discoveredBy: e.discoveredBy?.displayName ?? null, providersRaw: e.providers, consumersRaw: e.consumers,
  };
}
// A container is namespace/pod/container and a pod namespace/pod in Turbonomic's names.
const K8S_CLASSES = new Set(["Container", "ContainerPod", "WorkloadController", "ContainerSpec"]);
function toTurboAction(a) {
  const t = a.target || {};
  const saving = (a.stats || []).find((s) => s.name === "costPrice" &&
    (s.filters || []).some((f) => f.type === "savingsType" && f.value === "savings"));
  return {
    uuid: a.uuid, actionType: a.actionType, actionState: a.actionState, actionMode: a.actionMode,
    details: a.details, category: a.risk?.category ?? null, severity: a.risk?.severity ?? null,
    reason: a.risk?.description ?? null, createTime: a.createTime ?? null, target: t.uuid ? toEntity(t) : null,
    namespace: K8S_CLASSES.has(t.className) && (t.displayName || "").includes("/") ? t.displayName.split("/")[0] : null,
    savingsPerHour: saving?.value ?? null,
  };
}
function toVersion(v) {
  return {
    id: v.id, version: v.version, status: v.status, latest: v.latest, description: v.description,
    businessUnit: v.business_units?.name ?? v.business_name ?? null, revenue: v.revenue ?? null,
    deploymentCount: v.deployment_count ?? null, componentCount: v.component_count ?? null,
    buildArtifactCount: v.build_artifact_count ?? null, createdOn: isoSeconds(v.created_on),
    applicationId: v.application_id,
  };
}
function toFinding(f) {
  return {
    id: f.id, cve: f.cve, cvssScore: f.cvss_score, riskScore: f.risk_score, priority: f.priority,
    assessmentState: f.assessment_state, hasFix: f.has_fix, fixedVersion: f.fixed_version || null,
    packageName: f.package_name, packageVersion: f.package_version, packageType: f.package_type,
    image: f.scan_object_id, imageDigest: f.scan_object_attr2 ?? null, applicationName: f.application_name,
    version: f.version, scanDate: isoSeconds(f.scan_date),
  };
}
function toExposure(x) {
  return {
    id: x.id, ruleName: x.rule_name, description: x.description, severity: x.severity, priority: x.priority,
    status: x.status, scanType: x.scan_type, exposureType: x.exposure_type, path: x.exposure_path,
    totalFindings: x.total_findings, tools: x.tool_names,
  };
}
// The seeded status was written once, so it goes stale as the dates pass. The status served is
// worked out from the expiry date against today: EXPIRED once past, EXPIRING within 30 days.
const DAY_MS = 24 * 3600 * 1000;
export function certificateStatus(stored, validTo, now = Date.now()) {
  const end = validTo ? new Date(validTo).getTime() : NaN;
  if (Number.isNaN(end) || (stored && !/^(VALID|EXPIRING|EXPIRED)$/i.test(stored))) return stored ?? null;
  if (end < now) return "EXPIRED";
  if (end - now < 30 * DAY_MS) return "EXPIRING";
  return "VALID";
}
// The seeded lab CA has a name that reads like an internal host. It is served under a generic one.
const ISSUERS = { "CN=itom-lab-issuing-ca": "CN=Example Issuing CA" };
function toCertificate(c) {
  return {
    id: c.id, subject: c.subject, issuer: ISSUERS[c.issuer] ?? c.issuer,
    status: certificateStatus(c.status, isoSeconds(c.validity_end_date)), certificateType: c.certificate_type,
    clusterName: c.cluster_name, dnsNames: c.dns_names, environmentName: c.environment?.name ?? null,
    namespaces: c.namespaces, owner: c.owner, validFrom: isoSeconds(c.validity_start_date),
    validTo: isoSeconds(c.validity_end_date),
  };
}
function toConcertAction(a) {
  const meta = a.target_component_metadata || {};
  return {
    id: a.id, applicationName: a.application_name, applicationVersion: a.application_version,
    category: a.action_category, type: a.action_type, subtype: a.action_subtype, status: a.status,
    description: parseJson(a.action_details).description ?? null, riskType: a.risk_type, nfrTypes: a.nfr_types,
    image: meta.image_name ?? meta.image ?? null, imageTag: meta.image_tag ?? null, createdAt: isoSeconds(a.create_date),
  };
}
function toPosture(p) {
  return {
    id: p.id, name: p.name, applicationName: p.app_name, applicationVersion: p.app_release_version,
    deploymentName: p.app_deployment_name, environmentName: p.env_name, lastAssessedScore: p.last_assessed_score,
    expectedScore: p.expected_score, averageScore: p.average_score, lastAssessedRisk: p.last_assessed_risk,
    recommendations: p.last_assessed_recommendations, lastAssessedOn: p.last_assessed_on ?? null,
  };
}
function toEvent(e) {
  return { ...e, start: iso(e.start), end: iso(e.end), cluster: e.cluster || null,
    serviceId: e.serviceId || null, applicationId: e.applicationId || null };
}
function toSlo(s) {
  return {
    id: s.id, name: s.name, target: s.target, blueprint: s.indicator?.blueprint ?? null,
    threshold: s.indicator?.threshold ?? null,
    timeWindowDays: s.timeWindow?.durationUnit === "day" ? s.timeWindow.duration : null,
    applicationId: s.entity?.applicationId ?? null, tags: s.tags,
  };
}

const SEVERITY_RANK = { UNKNOWN: 0, NORMAL: 1, MINOR: 2, MAJOR: 3, CRITICAL: 4 };
const severityKey = (a) => SEVERITY_RANK[a.risk?.severity ?? ""] ?? 0;
// Turbonomic's actions by severity (then uuid), highest first unless `ascending`.
const bySeverity = (list, ascending) => [...list].sort((x, y) =>
  (severityKey(x) - severityKey(y) || byteCmp(x.uuid, y.uuid)) * (ascending ? 1 : -1));
const turboActions = async () => (await table("turbo_action")).map((a) => clean(a));
const marketActions = () => cached("turbo_actions", async () => bySeverity(await turboActions(), false).map(toTurboAction));
// Entities as the search serves them, by name; providers and consumers from the supply chain.
const entities = () => cached("turbo_entities", async () => (await table("turbo_entity")).map((e) => clean(e)));
const supply = () => cached("turbo_supply", async () => {
  const known = new Map((await entities()).map((e) => [e.uuid, e]));
  const providers = new Map(), consumers = new Map();
  const base = (e) => ({ uuid: e.uuid, displayName: e.displayName, className: e.className });
  for (const edge of await table("turbo_supply_edge")) {
    const c = known.get(edge.consumer), p = known.get(edge.provider);
    if (!c || !p) continue;
    if (!providers.has(c.uuid)) providers.set(c.uuid, []);
    if (!consumers.has(p.uuid)) consumers.set(p.uuid, []);
    providers.get(c.uuid).push(base(p));
    consumers.get(p.uuid).push(base(c));
  }
  return { providers, consumers };
});
const searchEntities = async (types) => {
  const list = (await entities()).filter((e) => !types?.length || types.includes(e.className));
  const key = (e) => [String(e.displayName || "").toLowerCase(), e.uuid || ""];
  return list.sort((x, y) => byteCmp(key(x)[0], key(y)[0]) || byteCmp(key(x)[1], key(y)[1]));
};
const applications = async () => (await table("concert_application")).map((a) => clean(a));
const versions = (appId) => cached(`concert_versions:${appId}`, async () =>
  (await table("concert_version")).filter((v) => v.application_id === appId)
    .sort((x, y) => (y.created_on - x.created_on) || byteCmp(y.id, x.id))
    .map((v) => toVersion({ application_id: appId, ...clean(v) })));
// CVE findings of a version by risk score, highest first (then id, as Concert's sort).
const findings = (appId, rid) => cached(`concert_cves:${rid}`, async () =>
  (await rowsFor("concert_cve_finding", "version_id", rid)).map((f) => clean(f))
    .sort((x, y) => ((y.risk_score ?? 0) - (x.risk_score ?? 0)) || byteCmp(String(y.id), String(x.id))).map(toFinding));
const exposures = (appId, rid) => cached(`concert_exp:${rid}`, async () =>
  (await rowsFor("concert_exposure", "version_id", rid)).map((x) => toExposure(clean(x))));
const concertActions = () => cached("concert_actions", async () =>
  (await table("concert_action")).map((a) => toConcertAction(clean(a))));
// Resilience postures by last assessed score, lowest first (then id), as Concert lists them.
const postures = () => cached("concert_postures", async () => (await table("concert_posture"))
  .map((p) => clean(p))
  .sort((x, y) => ((x.last_assessed_score == null) - (y.last_assessed_score == null)) ||
    ((x.last_assessed_score ?? 0) - (y.last_assessed_score ?? 0)) || byteCmp(x.id, y.id))
  .map(toPosture));
const instanaApps = () => cached("instana_apps", async () =>
  (await table("instana_application")).sort((x, y) => byteCmp(x.label.toLowerCase(), y.label.toLowerCase()) || byteCmp(x.id, y.id)));
const events = async () => (await estateEvents(S)).map(toEvent);

const latestVersion = async (app) => {
  const vs = await versions(app.id);
  return vs.find((v) => v.latest) || vs.find((v) => v.version === app.version) || vs[vs.length - 1] || null;
};
const filterFindings = (list, { priority, hasFix, cve }) => list.filter((f) => has(f.priority, priority) &&
  (typeof hasFix !== "boolean" || f.hasFix === hasFix) && has(f.cve, cve));

export const itomResolvers = {
  Query: {
    itom_turbo_entities: root("itom_turbo_entities", async ({ types, name, first }) => {
      const all = await searchEntities(types);
      return take(all.filter((e) => has(e.displayName, name)), first).map(toEntity);
    }),
    itom_turbo_actions: root("itom_turbo_actions", async ({ actionType, severity, namespace, targetName, first }) =>
      take((await marketActions()).filter((a) => has(a.actionType, actionType) && has(a.severity, severity) &&
        (!namespace || a.namespace === namespace) && has(a.target?.displayName, targetName)), first)),
    itom_concert_applications: root("itom_concert_applications", async ({ name }) =>
      (await applications()).filter((a) => has(a.name, name)).map((a) => ({
        id: a.id, name: a.name, version: a.version, status: a.status, description: a.description,
        criticality: a.criticality, dataSensitivity: a.data_sensitivity, totalVersions: a.total_versions,
      }))),
    itom_concert_cve_findings: root("itom_concert_cve_findings", async ({ applicationName, first, ...f }) => {
      const out = [];
      for (const app of (await applications()).filter((a) => has(a.name, applicationName))) {
        const v = await latestVersion(app);
        if (v) out.push(...filterFindings(await findings(app.id, v.id), f));
      }
      return take(out.sort((a, b) => (b.riskScore ?? 0) - (a.riskScore ?? 0)), first);
    }),
    itom_concert_certificates: root("itom_concert_certificates", async ({ status, clusterName }) =>
      (await table("concert_certificate")).map((c) => toCertificate(clean(c))).filter((c) => has(c.status, status) && has(c.clusterName, clusterName))),
    itom_concert_actions: root("itom_concert_actions", async ({ applicationName, status }) =>
      (await concertActions()).filter((a) => has(a.applicationName, applicationName) && has(a.status, status))),
    itom_concert_postures: root("itom_concert_postures", async ({ applicationName }) =>
      (await postures()).filter((p) => has(p.applicationName, applicationName))),
    itom_instana_applications: root("itom_instana_applications", async ({ name }) =>
      (await instanaApps()).filter((a) => has(a.label, name)).map((a) => ({
        id: a.id, label: a.label, boundaryScope: a.boundaryScope, entityType: a.entityType || "APPLICATION",
        serviceIds: a.serviceIds || [] }))),
    itom_instana_events: root("itom_instana_events", async ({ type, state, cluster, minSeverity, first }) =>
      take((await events()).filter((e) => has(e.type, type) && has(e.state, state) && has(e.cluster, cluster) &&
        (!Number.isInteger(minSeverity) || e.severity >= minSeverity)), first)),
    itom_instana_slos: root("itom_instana_slos", async () =>
      (await table("instana_slo")).map((s) => toSlo(clean(s)))),
    itom_clusters: root("itom_clusters", async ({ name }) =>
      (await estateClusters(S)).filter((c) => has(c.name, name))),
  },
  itom_TurboEntity: {
    providers: async (e) => (e.providersRaw ?? (await supply()).providers.get(e.uuid) ?? []).map(toEntity),
    consumers: async (e) => (e.consumersRaw ?? (await supply()).consumers.get(e.uuid) ?? []).map(toEntity),
    actions: async (e) => bySeverity((await turboActions()).filter((a) => a.target?.uuid === e.uuid), true).map(toTurboAction),
  },
  itom_ConcertApplication: {
    versions: (a) => versions(a.id),
    cveFindings: async (a, args) => {
      const v = await latestVersion(a);
      return v ? take(filterFindings(await findings(a.id, v.id), args), args.first) : [];
    },
    exposures: async (a, { first }) => {
      const v = await latestVersion(a);
      return v ? take(await exposures(a.id, v.id), first) : [];
    },
    actions: async (a, { status }) => (await concertActions()).filter((x) => x.applicationName === a.name && has(x.status, status)),
    postures: async (a) => (await postures()).filter((p) => p.applicationName === a.name),
  },
  itom_ConcertVersion: {
    cveFindings: async (v, args) => take(filterFindings(await findings(v.applicationId, v.id), args), args.first),
    exposures: async (v, { first }) => take(await exposures(v.applicationId, v.id), first),
  },
  itom_InstanaApplication: {
    services: async (a) => {
      const members = new Set(a.serviceIds || []);
      return take((await estateServices(S)).filter((s) => members.has(String(s.id))), 200).map(instanaService);
    },
  },
  itom_Cluster: {
    objects: (c, args) => estateObjects(S, c.name, args.kind, args),
  },
};

// Fields with no resolver above read their own property, never a generated value.
export const completeItomResolvers = (schema) => completeResolvers(schema, "itom_", itomResolvers);

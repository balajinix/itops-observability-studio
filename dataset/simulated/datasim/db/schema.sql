-- Copyright IBM Corp. 2025, 2026
--
-- The datasim schema: the raw records the products in the simulated estate hold.
--
-- One table per kind of record a product serves: the Kubernetes API's clusters
-- and objects, Instana's infrastructure snapshots, application services,
-- endpoints, traces, events and application perspectives, ServiceNow's
-- tickets, and (for the ITOM estate) Turbonomic's and Concert's records. Each row is the
-- record as the product would return it (`doc`), beside the columns it is
-- looked up by. The estate API (datasim/itbench/api) reads these tables and
-- serves them as the products' APIs, the Kubernetes tables as each cluster's
-- Kubernetes API; nothing in UKG reads them directly.
--
-- This is datasim's own database. UKG's stores (the DAL, the registry, the
-- graphs) never hold simulator data, so swapping the simulator for real
-- products changes where the DAL reads from and nothing else.

CREATE SCHEMA IF NOT EXISTS datasim;

CREATE TABLE IF NOT EXISTS datasim.k8s_cluster (
    cluster     text PRIMARY KEY,
    domain      text NOT NULL,
    doc         jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS datasim.k8s_object (
    uid          text PRIMARY KEY,
    cluster      text NOT NULL,
    kind         text NOT NULL,
    api_version  text NOT NULL,
    namespace    text NOT NULL DEFAULT '',
    name         text NOT NULL,
    observed_at  timestamptz,
    doc          jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS k8s_object_cluster_kind ON datasim.k8s_object (cluster, kind);
-- One object by name, as the API gets one: dal-mcp's entity details ask this way.
CREATE INDEX IF NOT EXISTS k8s_object_name ON datasim.k8s_object (cluster, kind, namespace, name);

CREATE TABLE IF NOT EXISTS datasim.instana_snapshot (
    snapshot_id  text PRIMARY KEY,
    cluster      text NOT NULL,
    plugin       text NOT NULL,
    kind         text NOT NULL,
    uid          text NOT NULL DEFAULT '',
    label        text NOT NULL,
    doc          jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS instana_snapshot_plugin ON datasim.instana_snapshot (plugin);

CREATE TABLE IF NOT EXISTS datasim.instana_service (
    id       text PRIMARY KEY,
    cluster  text NOT NULL,
    label    text NOT NULL,
    doc      jsonb NOT NULL
);

CREATE TABLE IF NOT EXISTS datasim.instana_endpoint (
    id          text PRIMARY KEY,
    cluster     text NOT NULL,
    service_id  text NOT NULL,
    label       text NOT NULL,
    doc         jsonb NOT NULL
);

-- start_time is epoch milliseconds, as Instana reports it.
CREATE TABLE IF NOT EXISTS datasim.instana_trace (
    id          text PRIMARY KEY,
    cluster     text NOT NULL,
    start_time  bigint NOT NULL,
    doc         jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS instana_trace_start ON datasim.instana_trace (start_time, id);

-- end_ms is -1 while the event is open, as Instana reports it.
CREATE TABLE IF NOT EXISTS datasim.instana_event (
    event_id     text PRIMARY KEY,
    cluster      text NOT NULL,
    start_ms     bigint NOT NULL,
    end_ms       bigint NOT NULL,
    snapshot_id  text NOT NULL,
    doc          jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS instana_event_start ON datasim.instana_event (start_ms);

CREATE TABLE IF NOT EXISTS datasim.servicenow_incident (
    sys_id  text PRIMARY KEY,
    number  text NOT NULL,
    doc     jsonb NOT NULL
);

-- ---------------------------------------------------------------- ITOM
-- The ITOM estate (datasim/itom), which the release datasim-itom serves as
-- Instana's, Turbonomic's and Concert's REST APIs. The ITBench estate writes
-- none of these; over it they are empty and the routes that read them answer
-- empty. Each `doc` is the product's own item; its `_` key holds the estate's
-- bookkeeping (what it belongs to), which the API never serves.

-- Instana's application perspectives, each naming the services it groups.
CREATE TABLE IF NOT EXISTS datasim.instana_application (
    id     text PRIMARY KEY,
    label  text NOT NULL,
    doc    jsonb NOT NULL
);

-- Instana's releases (its change markers) and SLO configurations.
CREATE TABLE IF NOT EXISTS datasim.instana_release (
    id   text PRIMARY KEY,
    doc  jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.instana_slo (
    id   text PRIMARY KEY,
    doc  jsonb NOT NULL
);

-- Turbonomic: the targets that discovered the estate, its entities
-- (ServiceEntityApiDTO), the supply chain between them (consumer buys from
-- provider), and the actions the market recommends (ActionApiDTO).
CREATE TABLE IF NOT EXISTS datasim.turbo_target (
    uuid  text PRIMARY KEY,
    doc   jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.turbo_entity (
    uuid          text PRIMARY KEY,
    class_name    text NOT NULL,
    display_name  text NOT NULL,
    doc           jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS turbo_entity_class ON datasim.turbo_entity (class_name);
CREATE TABLE IF NOT EXISTS datasim.turbo_supply_edge (
    id             text PRIMARY KEY,
    consumer_uuid  text NOT NULL,
    provider_uuid  text NOT NULL,
    doc            jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.turbo_action (
    uuid         text PRIMARY KEY,
    target_uuid  text NOT NULL,
    action_type  text NOT NULL,
    doc          jsonb NOT NULL
);

-- Concert: applications (v2) and their versions, the environments they are
-- deployed into and each deployment of a version into one, the components of
-- a version with their source repositories and build artifacts, the CVE
-- findings on a version's packages, the infrastructure components (clusters
-- and hosts) a deployment runs on, and certificates.
CREATE TABLE IF NOT EXISTS datasim.concert_application (
    id    text PRIMARY KEY,
    name  text NOT NULL,
    doc   jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_version (
    id              text PRIMARY KEY,
    application_id  text NOT NULL,
    doc             jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_environment (
    id    text PRIMARY KEY,
    name  text NOT NULL,
    doc   jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_deployment (
    id              text PRIMARY KEY,
    application_id  text NOT NULL,
    version_id      text NOT NULL,
    environment_id  text NOT NULL,
    doc             jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_component (
    id              text PRIMARY KEY,
    application_id  text NOT NULL,
    version_id      text NOT NULL,
    name            text NOT NULL,
    doc             jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_cve_finding (
    id              text PRIMARY KEY,
    application_id  text NOT NULL,
    version_id      text NOT NULL,
    cve             text NOT NULL,
    doc             jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_exposure (
    id          text PRIMARY KEY,
    version_id  text NOT NULL,
    doc         jsonb NOT NULL
);
-- Resilience actions (the ingestion API's actions) and postures.
CREATE TABLE IF NOT EXISTS datasim.concert_action (
    id                text PRIMARY KEY,
    application_name  text NOT NULL,
    doc               jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_posture (
    id        text PRIMARY KEY,
    app_name  text NOT NULL,
    doc       jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_infra_component (
    id    text PRIMARY KEY,
    type  text NOT NULL,
    name  text NOT NULL,
    doc   jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS datasim.concert_certificate (
    id    text PRIMARY KEY,
    doc   jsonb NOT NULL
);

-- When the estate was loaded, and from what, so a reader can tell an empty
-- table from an unloaded one.
CREATE TABLE IF NOT EXISTS datasim.load (
    loaded_at  timestamptz NOT NULL DEFAULT now(),
    counts     jsonb NOT NULL
);

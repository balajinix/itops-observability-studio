# The ITOM estate's API contract

What release `datasim-itom` answers at
`http://datasim-itom.datasim-itom.svc.cluster.local:8090`: the ITOM estate
(`README.md` here) as Turbonomic's, Concert's and Instana's REST APIs, and each
cluster's Kubernetes API under `/k8s`. One base URL serves all three products,
so UKG's Turbonomic, Concert and Instana endpoints (and ITOM's DAL's
`TURBONOMIC_URL`, `TURBO_LITE_URL`, `CONCERT_API_URL` and `INSTANA_BASE_URL`)
are all that URL. The routes are in `../itbench/api/itom_routes.py` and
`../itbench/api/estate_api.py`.

Every response is held to the response schema of the spec operation it
mirrors, vendored from the specs ITOM's DAL carries into `contract/`
(`contract/vendor.py` says how; each file names its source):

| Product | Spec (in ITOM's `data-model-graphql`) | Vendored |
|---|---|---|
| Turbonomic | `src/mesh/turbonomic/swagger.json` (Swagger 2.0, basePath `/vmturbo/rest`) | `contract/turbonomic.json` |
| Concert | `src/mesh/concert/openapi-v2.json` | `contract/concert.json` |
| Instana | `src/mesh/instana/openapi.json` | `contract/instana.json` |

`tests/test_itom_routes.py` issues every call below and validates each answer;
`tests/itom_calls.py` holds the calls with the DAL client line that makes each.

Client lines are in ITOM's DAL, `data-model-graphql` (branch
`itom-integration`), relative to `src/clients/` unless a path says otherwise.

**Authentication** is accepted and never checked. Turbonomic's login answers a
`JSESSIONID` cookie for any credentials; `Authorization: Bearer`, Concert's
`Authorization: C_API_KEY ...` and `InstanceId`, and Instana's
`authorization: apiToken ...` and `X-CSRF-Token` are read by nothing.

**Product paths.** Every route also answers under `/turbonomic` and
`/concert` (`/turbonomic/api/v3/search`), the product paths ITOM's DAL appends
to a platform URL in its multi-group mode, and Turbonomic's under
`/vmturbo/rest` as well as `/api/v3`.

## Turbonomic

Paging, as Turbonomic pages: `cursor` is the offset a page starts at (a
string), `limit` its size. Every list answers `x-total-record-count` (all
matching rows) and, while rows remain, `x-next-cursor`; the last page has
none. No `limit` is the whole list. Errors are Turbonomic's ErrorApiDTO,
`{"type": "Error", "exception", "message", "timestamp"}` (the swagger declares
no error schema). Lists are JSON arrays.

| Method | Path | Parameters | Paging | Answers | Spec operation | DAL client |
|---|---|---|---|---|---|---|
| POST | `/api/v3/login` | `username`, `password` in the query or a form body | | AuthApiDTO-like user, `Set-Cookie: JSESSIONID=...` | none (not in the swagger) | `turbonomicClient.js:82`, `turboLiteClient.js:53` |
| GET | `/api/v3/search` | `types` (repeated or comma-joined), `scopes`, `q` (regex on name), `state`, `environment_type`, `order_by` (NAME, SEVERITY, COST), `ascending`, `detail_type` (compact, entity, aspects) | cursor, limit | `[ServiceEntityApiDTO]` | getSearchResults | `turbonomicClient.js:747`, `:802`; `turboLiteClient.js:137`, `:186`, `:234` |
| POST | `/api/v3/search` | body GroupApiDTO: `className`, `criteriaList` (`entityByVendorId` and name filters, `RXEQ`/`EQ`/`RXNEQ`), `logicalOperator`; query `q`, `order_by`, `ascending` | cursor, limit | `[ServiceEntityApiDTO]` | getMembersBasedOnCriteria | `turbonomicClient.js:562`, `turboLiteClient.js:624` |
| GET | `/api/v3/entities/{uuid}` | `include_aspects` | | ServiceEntityApiDTO with `providers`, `consumers`, `vendorIds` | getEntityByUuid | `turbonomicClient.js:1514` |
| GET | `/api/v3/entities/{uuid}/supplychains` | `types`, `environment_type`, `detail_type=entity` (adds `instances`) | | SupplychainApiDTO `{seMap: {className: SupplychainEntryDTO}}` | getSupplyChainByEntityUuid | `turboLiteClient.js:348` |
| POST | `/api/v3/entities/{uuid}/actions` | body ActionApiInputDTO (`actionStateList`, `actionTypeList`, `riskSeverityList`, ...); `order_by`, `ascending` | cursor, limit | `[ActionApiDTO]` | getActionsByEntityUuid | `turbonomicClient.js:1158` |
| GET | `/api/v3/entities/{uuid}/actions` | `order_by`, `ascending` | cursor, limit | `[ActionApiDTO]` | getCurrentActionsByEntityUuid | |
| GET | `/api/v3/entities/{uuid}/aspects` | | | map of EntityAspect | getAspectsByEntityUuid | `turbonomicClient.js:662`, `:889` |
| GET | `/api/v3/entities/{uuid}/stats` | | | `[StatSnapshotApiDTO]` | getEntityStatsByUuid | `turbonomicClient.js:1451` |
| GET | `/api/v3/markets/Market/supplychains` | `types`, `detail_type=entity` (adds `instances`, each with its `providers` and `consumers`) | | SupplychainApiDTO over every entity | getSupplychainByMarketUuid | none (UKG's turbonomic adapter: every entity's providers, for its edges) |
| GET | `/api/v3/markets/Market/actions` | `order_by`, `ascending`, `environment_type`, `detail_level` | cursor, limit | `[ActionApiDTO]` | getCurrentActionsByMarketUuid | `turbonomicClient.js:1387` |
| POST | `/api/v3/markets/Market/actions` | body ActionApiInputDTO | cursor, limit | `[ActionApiDTO]` | getActionsByMarketUuid | `turbonomicClient.js:1325` |
| GET | `/api/v3/targets` | | cursor, limit | `[TargetApiDTO]` | getTargets | `turboLiteClient.js:751` |
| POST | `/api/v3/groups` | body GroupApiDTO (`groupType`, `scope`, `temporary`) | | GroupApiDTO with `memberUuidList`: the entities of `groupType` in the scope's supply chain | createGroup | `turboLiteClient.js:540` |
| GET | `/vmturbo/rest/groups/{uuid}/members` | | | 404: the estate defines no groups | getMembersByGroupUuid | `turbonomicClient.js:402` |
| GET | `/vmturbo/rest/users/me` | | | UserApiDTO, `scope: []` (full access) | getLoggedUser | `turbonomicClient.js:282`, `:382` |

## Concert

Paging: core lists take `page_number` (from 1) and `page_size` (1 to 2000,
default 10) and answer `{"pagination": CorePagination, "<items>": [...]}`,
CorePagination being `total_count`, `total_pages`, `page_size`, `page_number`,
and `next_page`/`previous_page` where there is one. The ingestion searches take
`pagination: {page, page_size}` in the body and answer **201** with
IngestionPagination (`total_records`, `total_pages` (at least 1),
`current_page`, `page_size`). Errors are CoreErrorResponse
(`trace`, `message`, `exception`, `message_code`, `more_info`, `status_code`,
`errors`). `filter=field:value` and `search` filter where the spec lists them.

| Method | Path | Parameters | Paging | Answers | Spec operation | DAL client |
|---|---|---|---|---|---|---|
| GET | `/core/api/v2/applications` | `search`, `filter` (name, status), `sort_by`, `sort_direction` | page | `{pagination, applications: [ApplicationV2]}` | list_applications_v2 | Mesh `list_applications_v2` (`src/resolvers/applications/fetching.js:167`) |
| GET | `/core/api/v2/applications/{id}` | | | ApplicationV2 | get_application_v2 | `concertClient.js:1407`, `:782` |
| GET | `/core/api/v2/applications/{id}/versions` | `filter=status:`, `sort_by`, `sort_direction` | page | `{pagination, versions: [ApplicationV2Version]}` (with `business_units`, `revenue`) | list_application_versions | `concertClient.js:1423` |
| GET | `/core/api/v2/applications/{id}/versions/{rid}` | | | ApplicationV2Version | get_application_version | |
| GET | `.../versions/{rid}/deployments` | `search`, `sort_by`, `sort_direction` | page | `{pagination, deployments: [Deployment]}` | list_application_version_deployments | `concertClient.js:1520` |
| GET | `.../versions/{rid}/components` | `search`, `sort_by` | page | `{pagination, components: [ApplicationComponentV2]}` with `source_repos` and `build_artifacts` (image digests) | list_application_version_components | Mesh `list_application_version_components` (ukg-ingestion) |
| GET | `.../versions/{rid}/cve_findings` | `sort_by` (cve, cvss_score, priority, risk_score), `sort_direction`, `filter` (has_fix, assessment_state) | page | `{pagination, cve_findings: [VulnerabilityFinding]}` | list_application_version_cve_findings | `concertClient.js:1853`; Mesh (ukg-ingestion) |
| GET | `.../versions/{rid}/exposures` | `sort_by`, `sort_direction`, `show_unique` | page | `{pagination, exposures: [Exposures]}` | list_application_exposures_v2 | `concertClient.js:1939` |
| GET | `/core/api/v1/applications` | `search` | page | `{pagination, applications: [Application]}` | list_all_applications | `concertClient.js:1265` |
| GET | `/core/api/v1/applications/{id}/environments` | `release_version` | page | `{pagination, environments: [Environment]}` | list_application_environments | `concertClient.js:2582` |
| GET | `/core/api/v1/applications/{id}/exposures` | `show_unique` | page | `{pagination, exposures}` (the latest version's) | list_application_exposures | `concertClient.js:1891` |
| GET | `/core/api/v2/environments/{eid}/deployments` | `application_name`, `application_version`, `search`, `sort_by`, `sort_direction` | page | `{pagination, deployments: [Deployment]}` | list_environment_deployments | `concertClient.js:2599` |
| GET | `/core/api/v1/build_artifacts/{id}/cves` | `sort_by`, `sort_direction` | page | `{pagination, cves: [Vulnerability]}` | list_build_artifact_cves | `concertClient.js:376` |
| GET | `/core/api/v1/certificates` | `is_archived`, `search` | page | `{pagination, certificates: [CertificateSummary]}` | list_certificates | `concertClient.js:848` |
| GET | `/core/api/v1/vulnerability/cve_highlights` | `filter` (application_id, application_releases_id), `dimension` | | VulnerabilitiesCveHighlightSummary | get_cve_highlights | `concertClient.js:1604` |
| POST | `/ingestion/api/v1/infrastructure/search` | body `filters {logic, conditions [{field, operator, value}]}` over `type`, `sub_type`, `name` and the like, and `environment_name`, `deployment_name` (the deployments a component serves); `sort` | body page | **201** `{pagination, components: [Components]}` | search_infrastructure_components | Mesh `search_infrastructure_components` (ukg-ingestion) |
| POST | `/ingestion/api/v1/actions/search` | body `filters` over `application_name`, `status` (IN), ...; `sort` | body page | **201** `{pagination, actions: [Action]}` | search_actions | `concertClient.js:2023` |
| GET | `/ingestion/api/v1/exposure_assessments` | `application_name`, `start` (a page index from 0), `page_size` (to 500) | start | `{exposure_assessments: [...]}`: one row per exposure of every version, keyed by `findings_id` (the exposure's id) | none (not in the spec) | none (UKG's concert adapter, `docs/source-contracts/concert.md`) |
| GET | `/ingestion/api/v1/vulnerability_assessments` | `application_name`, `start`, `page_size` (to 500) | start | `{vulnerability_assessments: [...]}`: one row per CVE finding, keyed by `findings_id` (the finding's id), with its package's `purl` and the image's `image_digest` | none (not in the spec) | none (UKG's concert adapter) |
| GET | `/ingestion/api/v1/scores` | `application_id` or `application_name`, `application_version`, `scope` | | ScoresResponse | get_scores | `concertClient.js:1794` |
| GET | `/resilience/assessment/api/v1/posture` | `filter=app_name:...`, `search`, `sort_by`, `sort_direction` | page (default size 50) | `{items: [PostureResponse], pagination}` | listPostures | `concertClient.js:2257` |

The two assessment feeds are what UKG's Concert adapter has always read (they
are the ingestion API's, and Concert's spec does not list them); a page shorter
than `page_size` is the last, and an unknown application is a 404.

Not served (404 with a CoreErrorResponse): `/resilience/grader/api/v1/resilience_highlights`
(`concertClient.js:1753`, not in the spec) and the deployment SBOM download
(`.../deployments/{id}/sbom`, an octet stream). The DAL treats either failing
as no data.

## Instana

Instana's routes the ITBench estate already had (`../itbench/api/README.md`)
answer the ITOM estate too: snapshots, application services and endpoints,
traces, events, the matrix paths. What this estate adds:

| Method | Path | Parameters | Paging | Answers | Spec operation | DAL client |
|---|---|---|---|---|---|---|
| GET | `/api/application-monitoring/applications` | `nameFilter`, `applicationBoundaryScope`, `page`, `pageSize` | page, pageSize | ApplicationResult `{items, page, pageSize, totalHits}` | getApplications | `instanaClient.js:7592` |
| GET | `/api/application-monitoring/applications;id={appId}/services` | `page`, `pageSize`, `includeSnapshotIds`, `windowSize` | page, pageSize | ServiceResult: the perspective's services, with `types` (HTTP, DATABASE, MESSAGING) and `technologies` | getApplicationServices | `instanaClient.js:7788` |
| POST | `/api/infrastructure-monitoring/analyze/entities` | body `type` (plugin), `tagFilterExpression` (EXPRESSION and TAG_FILTER, EQUALS and the rest), `metrics`, `pagination {retrievalSize (to 200), cursor}`, `timeFrame`, `order` | `next` cursor while `canLoadMore` | InfrastructureEntitiesResult `{items: [InfrastructureItem], canLoadMore, next, totalHits, adjustedTimeframe}` | getEntities | `instanaClient.js:9258`, `:9048`, `:9451`, `:9487` |
| GET | `/api/infrastructure-monitoring/snapshots/{id}` | `to`, `windowSize` | | SnapshotItem; a pod's `data` keyed as a live tenant's (`containers.itemIds`, `containers.data.<runtime id>.imageId`) | getSnapshot | `instanaClient.js:9301`, `:9114`, `:7747` |
| GET | `/api/events` | `eventTypeFilters` (INCIDENT, ISSUE, CHANGE), `to`, `windowSize` | | `[EventResult]`; service issues carry `entityType: SERVICE` and `serviceId` | getEvents | `instanaClient.js:9187` |
| GET | `/api/events/events-query` | `query` (`field:value`, AND, OR, NOT, parentheses over `entity.type`, `event.type`, `event.state`, ...), `orderDirection` | | `[event]` with `applicationId` on application incidents | none (not in the spec) | `instanaClient.js:1566` |
| GET | `/api/releases` | `from`, `to`, `maxResults` | | `[ReleaseWithMetadata]`, Instana's change markers, one per deployed version | getAllReleases | `instanaClient.js:7564` |
| GET | `/api/settings/slo` | `page`, `pageSize` | page, pageSize | PaginatedResult of SLOConfigWithRBACTag | getAllSloConfigs | `instanaClient.js:1929` |
| GET | `/api/csrf/token` | | | 204, `x-csrf-token` header | none (not in the spec) | `src/utils/security/csrfTokenManager.js:99` |
| POST | `/api/graphql` | `{query, variables}`: `allApplications` | `first`, `after` (cursor) | `{data: {allApplications: {edges, pageInfo}}}` | none (Instana's GraphQL API) | `instanaGraphQLClient.js:428`, `instanaClient.js:7645` |

The GraphQL route answers the two queries ITOM's DAL sends, and nothing else:
the perspectives list (`edges { cursor node { id name boundaryScope entityType } } pageInfo`)
and one perspective's services with their infrastructure, aliased and filtered
by plugin (`crioContainers: infrastructure(first: 200, filter: { plugin: { eq: "crio" } })`).
It is not a GraphQL engine: it reads the query's shape, not its selection, so
a node carries `id`, `name` and `plugin` whatever was selected. Any other
query answers `{data: null, errors: [...]}`.

## Kubernetes

As for the ITBench estate (`../itbench/api/README.md`): `GET /k8s/clusters`
(`k3s-main`, `ocp-east`) and each cluster's cluster-wide lists under
`/k8s/{cluster}`, paged by `limit` and `continue`.

## Calls ITOM's DAL makes

What ITOM's DAL sends upstream to answer the GraphQL queries ukg-ingestion
sends it (`instanaEntities`, `turbonomicEntities` for its 13 types and the
connectivity and vendor id queries, `entities`, `applications(options:
{concertOnly: true})` with its version tree, and the Mesh passthroughs
`list_application_version_components`, `list_application_version_cve_findings`
and `search_infrastructure_components`), traced resolver by resolver. Every one
is served above. Resolver paths are under `src/resolvers/`.

| GraphQL field | Resolver | Upstream call | Client |
|---|---|---|---|
| `instanaEntities` | `instana/queries.js:266`, `:298` | `GET /api/application-monitoring/applications?page&pageSize=200` until `totalHits` | `instanaClient.js:7592` |
| | `:304` fetchServices | `GET /api/application-monitoring/applications;id={app}/services?page&pageSize=200&windowSize` per perspective | `instanaClient.js:7788` |
| | fetchServices | `GET /api/events?windowSize&eventTypeFilters=ISSUE&state=open&pageSize=200` (service health) | `instanaClient.js:9187` |
| | fetchInfraEntities | `POST /api/graphql` (the perspective's namespaces), then `GET /snapshots/{namespace}` for its uid | `instanaClient.js:7645`, `:7747` |
| | fetchInfraEntities, per namespace | `POST analyze/entities` type kubernetesPod (namespace and phase), then `GET /snapshots/{pod}` per pod | `instanaClient.js:9258`, `:9301` |
| | fetchInfraEntities, per namespace | `POST analyze/entities` types kubernetesDeployment, kubernetesStatefulSet, kubernetesDaemonSet, then `GET /snapshots/{workload}` | `instanaClient.js:9048`, `:9114` |
| | | `POST analyze/entities` type kubernetesNode; type host | `instanaClient.js:9451`, `:9487` |
| | | `GET /api/settings/slo`; `GET /api/events/events-query` (application incidents); `GET /api/releases?maxResults=200` | `instanaClient.js:1929`, `:1566`, `:7564` |
| | (JWT mode) | `GET /api/csrf/token` | `src/utils/security/csrfTokenManager.js:99` |
| `turbonomicEntities` | `entities/queries.js:664`, `:694` | `GET /api/v3/search?limit&order_by=NAME&ascending=true&detail_type=entity&types={type}` per type | `turbonomicClient.js:747` |
| | `:726` | `GET /api/v3/markets/Market/actions?limit=500&order_by=SEVERITY&ascending=false&detail_level=STANDARD`, following `x-next-cursor` | `turbonomicClient.js:1387` |
| `Entity.actions` | `entities/typeResolvers.js:94` | `POST /api/v3/entities/{uuid}/actions?...` for each entity with no market action | `turbonomicClient.js:1158` |
| `Entity.providers`, `consumers`, `vendorIdEntries` | `entities/typeResolvers.js:261` | `GET /api/v3/entities/{uuid}` | `turbonomicClient.js:1514` |
| (basic auth) | | `POST /api/v3/login?username&password`, cookie `JSESSIONID` | `turbonomicClient.js:82` |
| `entities` | `entities/queries.js:20` | `GET /vmturbo/rest/users/me` (and `/groups/{g}/members` per scope group) | `turbonomicClient.js:282`, `:382`, `:402` |
| | | `GET /api/v3/search` with `q`, `scopes`, `cursor`, `order_by`; `limit=1` for the total | `turbonomicClient.js:747`, `:802` |
| | | TurboLite: `POST /api/v3/login` (form), `GET /api/v3/search?types=A,B`, `scopes=a,b`, `GET /api/v3/targets` following `x-next-cursor` | `turboLiteClient.js:53`, `:137`, `:234`, `:751` |
| | | `GET /api/v3/entities/{uuid}/aspects`, `/stats` | `turbonomicClient.js:662`, `:889`, `:1451` |
| `applications(options:{concertOnly:true})` | `applications/queries.js:106`, `:414` | Turbonomic `POST /api/v3/search?q=&cursor=0&limit=1000&order_by=SEVERITY&ascending=false` body `{className: BusinessApplication}` | `turbonomicClient.js:562` |
| | `:398` | TurboLite targets and BusinessApplications | `turboLiteClient.js:751`, `:137` |
| | `:432`, `applications/fetching.js:530` | Instana `POST /api/graphql` allApplications, following `endCursor` | `instanaGraphQLClient.js:428` |
| | `:434`, `fetching.js:167` | Mesh `list_applications_v2`: `GET /core/api/v2/applications?page_size=100&page_number=N` | |
| `Application.version` | `applications/typeResolvers.js:495` | `GET /core/api/v2/applications/{id}` | `concertClient.js:1407` |
| `Application.concertVersions` | `typeResolvers.js:2391` | `GET .../versions?page_size=100&page_number=N`; `GET .../versions/{rid}/deployments` | `concertClient.js:1423`, `:1520` |
| `deployments.resilienceScore` | `typeResolvers.js:2454` | `GET /core/api/v2/applications/{id}`; `GET /resilience/assessment/api/v1/posture?...&filter=app_name:{name}` | `concertClient.js:782`, `:2257` |
| `Application.cves` | `typeResolvers.js:1041`, `applications/resilienceActions.js:994` | `GET .../versions/{rid}/cve_findings?page_size=100&page_number=1&sort_by=risk_score&sort_direction=desc` | `concertClient.js:1853` |
| | `applications/queries.js:814` (Turbonomic-linked apps) | TurboLite `POST /api/v3/groups` (Image group of the BusinessApplication), `GET /api/v3/search?scopes=`, then Concert `GET /core/api/v1/build_artifacts/{id}/cves` per image | `turboLiteClient.js:540`, `concertClient.js:376` |
| `Application.exposures` | `typeResolvers.js:1195`, `applications/protect.js:678` | `GET .../versions/{rid}/exposures`, else `GET /core/api/v1/applications/{id}/exposures`, else `GET /core/api/v1/applications` | `concertClient.js:1939`, `:1891`, `:1265` |
| `Application.revenue`, `businessUnit` | `typeResolvers.js:1310`, `:1319`, `protect.js:882` | the versions; `GET /core/api/v1/vulnerability/cve_highlights?filter=application_id:{id}&dimension=developer`; `GET /ingestion/api/v1/scores?...`; `GET /resilience/grader/api/v1/resilience_highlights` (not served) | `concertClient.js:1604`, `:1794`, `:1753` |
| `Application.resilienceActions` | `typeResolvers.js:893`, `resilienceActions.js:2174` | `POST /ingestion/api/v1/actions/search` | `concertClient.js:2023` |
| Mesh `list_application_version_components` | ukg-ingestion | `GET .../versions/{rid}/components?page_size=100&page_number=N` | |
| Mesh `list_application_version_cve_findings` | ukg-ingestion | `GET .../versions/{rid}/cve_findings?page_size=100&page_number=N` | |
| Mesh `search_infrastructure_components` | ukg-ingestion | `POST /ingestion/api/v1/infrastructure/search` (environment and deployment conditions), 201 | |

Not served, because no field ukg-ingestion selects reaches them:
`POST /api/v3/actions/stats` (`turbonomicClient.js:1262`) and the Turbonomic
group members of a user's scope groups (the estate's user has full access, so
the DAL never asks).

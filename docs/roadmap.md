---
doc_authority: intent
---

# Local-First DataOps Roadmap

> **Status:** Target plan. Phase 0 and Phase 1 are complete; Phases 2–7 remain
> target work. Implementation status is tracked by the phase milestones in
> [`tickets.md`](tickets.md). The system boundary diagram and entity sketch live
> in [`architecture.md`](architecture.md).

The platform is organized as three intersecting planes rather than a
left-to-right pipeline:

- **Data & Compute** — where bytes land, transform, and get indexed: the open
  lakehouse, ephemeral embedded compute, and the vector store.
- **Control & Contract** — where changes are gated before production:
  producer-aware data contracts, AST-aware CI/CD, and virtual data environments.
- **Observability & Governance** — where runtime state, blast radius, tag-driven
  privacy, and cost are tracked: OpenLineage, statistical drift monitors, and
  FinOps telemetry.

The same split is used by the project board's **Plane** field.

## Phase summary

| Phase | Milestone | Primary deliverable | Status |
| --- | --- | --- | --- |
| 0 | Repo Hygiene, City Discovery & Dev Bootstrap | Repository hygiene, source config, synthetic fixtures, producer contract | Complete |
| 1 | Storage & Catalog Foundation | Garage, Postgres 18, Lakekeeper, and three scoped buckets | Complete |
| 2 | Dual-Track Ingestion & Shift-Left Contracts | Municipal adapters, Redpanda stream, contracts, DLQ | Target |
| 3 | SQLMesh Transformations, Spatial Joins & Virtual CI/CD | Normalization, ODA/ODB resolution, virtual environments | Target |
| 4 | Dagster Orchestration & OpenLineage/Marquez Spine | Software-defined assets, lineage, Iceberg maintenance | Target |
| 5 | Soda Core Observability & Tag-Driven Privacy Scrubbing | Quality monitors, leak gate, erasure workflow | Target |
| 6 | Unstructured RAG Pipeline & Eval Gate | LanceDB index, zero-PII embedding, promotion gate | Target |
| 7 | Boring Semantic Layer, FinOps, Chaos GameDay & Map North Star | Semantic/MCP layer, cost telemetry, resilience, map | Target |

## 1. North Star and core decisions

### North Star

A zoomable, privacy-safe interactive map of building footprints and permit
activity across Canadian municipalities. A time slider scrubs forward and
backward through construction and redevelopment history. The map is backed by
de-identified, time-interval-modeled core tables and a semantic/MCP layer that
allows safe LLM-driven exploration of areas and timelines.

### Domain-named schemas and selective materialization

Schemas follow domain and contract boundaries instead of physical
bronze/silver/gold tiers: `ingest_source`, `ingest_transactions`,
`core_spatial`, and `mart_analytics`.

Heavy compute boundaries are materialized physically:

- EPSG:3347 spatial joins;
- SCD Type 2 ownership history;
- temporal permit lifecycles;
- H3 hex rollups.

Lighter analytical cuts stay as virtual SQLMesh VIEWs behind the semantic
layer.

### Producer ownership

External municipal APIs are not under our control. Their data lands raw per
city with schema evolution enabled and is normalized downstream in Core. The
internal synthetic `property_transactions` stream is under our control and
enforces strict shift-left contracts with Dead-Letter Queue (DLQ) routing at
ingestion.

## 2. Data core and the four archetypes

### Spatial anchor: ODA-first geocoding and ODB footprints

**Municipal building permits** are the dynamic starter set. Multi-city open
permit feeds (CKAN, ArcGIS FeatureServer) are selected after a short Phase 0
availability check across the target cities.

**StatCan Open Database of Addresses (ODA)** is the primary national geocoding
lookup. It attaches `(longitude, latitude)` coordinates to municipal permits,
most of which do not export native coordinates. A city feed that does include
native geometry bypasses ODA directly.

**StatCan Open Database of Buildings (ODB)** descriptive metadata columns
(`year_built`, `units`, `floors`, `sq_ft`, `height`) are intentionally ignored
because they are predominantly empty `..` placeholders. The ODB POLYGON
footprints in Statistics Canada Lambert (EPSG:3347) provide three useful
signals:

1. A persistent physical entity key (`odb_id`) that links multi-year permits
   and synthetic sales.
2. Derived physical geometry: `ST_Area(geom)` for ground footprint in m² and
   `ST_Perimeter(geom)` for building scale.
3. Greenfield/infill detection when a valid permit point matches zero ODB
   polygons within 15 m.

Additional supplemental data, such as crown projects, may be added later to
fill gaps in specific permit categories.

### The four archetypes

| Archetype | Source split | Implementation | What it exercises |
| --- | --- | --- | --- |
| **1. Mutable state entities (CDC)** | Real replay plus synthetic stream | Unrolled municipal permit lifecycles (`APPLICATION_DATE` → `ISSUED_DATE` → `COMPLETED_DATE` plus `REVISION_NUM`) paired with synthetic `property_transactions` title states (`LISTED` → `CONDITIONAL` → `CLOSED` → `REGISTERED`). | Incremental MERGE idempotency, late-arriving watermarks, SCD Type 2 ownership history, and temporal intervals for time-slider queries. |
| **2. Nested event streams** | Synthetic stream | Real-time JSON `property_transactions` events with nested `grantors[]`, `grantees[]` (including ownership percentage splits), and `encumbrances[]` (mortgages, liens, easements), published through Redpanda. | Shift-left schema contracts, Dead-Letter Queues, and JSON unnesting with schema evolution. |
| **3. Regulated identity records (PII)** | Two-track: real municipal plus synthetic | Real municipal permits contain sole-proprietor `BUILDER_NAME` and exact street addresses, scrubbed at Core entry. Synthetic `property_transactions` carry the initial minimal PII surface: `owner_id`, `grantors[].name`, `grantees[].name`, and `grantees[].email`, confined to restricted ingestion and vault tables. `grantors[].name` is statically tagged `x-pii: true` alongside `owner_id`, `grantees[].name`, and `grantees[].email`, so all party names stay confined pre-wall. `phone`, `mailing_address`, and `tax_roll_id` are deferred to a later schema-migration exercise. | Tag-driven leak-prevention gates, tested with intentional CI and chaos leak fixtures, and OpenLineage-driven Iceberg positional deletes. |
| **4. Linked unstructured payloads** | Real text plus optional synthetic notes | Scrubbed real municipal permit `DESCRIPTION` text paired with optional synthetic `deed_covenants_or_notes` (heritage easements, right-of-way restrictions), joined to `odb_id` and de-identified permit/building state. | Text chunking, PII redaction before embedding, hybrid RAG metadata filtering, and LLM-as-a-Judge quality gates. |

Cross-archetype permit queueing (a `CLOSED` transfer queuing a follow-up
synthetic permit on the same `odb_id` 15–60 simulated days later) is deferred to
Phase 3, after the Core permit lifecycle exists.

### Provenance and local sizing

Every ingestion contract requires provenance fields:

- `_data_origin` — exactly one of `real`, `synthetic`, or `chaos`;
- `_source_id` — the configured source identifier; it is the envelope field
  (leading underscore), distinct from ODB's upstream `source_id` column and the
  `source_id` key in `ingestion/config/`;
- `_batch_id` — the deterministic batch/audit key.

| `_data_origin` | `_source_id` examples | Notes |
| --- | --- | --- |
| `real` | `statcan_odb_v3_on`, `statcan_oda_v1_on`, `toronto_building_permits`, `brampton_building_permits`, `kitchener_building_permits` | Runtime real data; never committed. |
| `synthetic` | `producer_stream`, `producer_backfill`, `synthetic_fixture` | Synthetic stream, backfill, and fixtures. |
| `chaos` | `chaos_injector` | Requires `_chaos_mode`; forbidden otherwise. |

Toronto Active and Cleared are two feeds under the single
`toronto_building_permits` source ID; `_source_url` distinguishes the resource.
Source ingest also carries `_ingested_at`, `_source_url`, and a nullable `_city`
(null for StatCan). `_chaos_mode` is required when `_data_origin` is `chaos` and
must be absent otherwise.

Real and synthetic records stay auditable across OpenLineage and filterable in
downstream queries.

**Phase 0 → Phase 2 migration:** the Phase 0 producer and pre-Phase-2 docs
use transitional labels (`real_seed`/`real_data`, `synthetic_stream`,
`synthetic_fixture`, `chaos_injected`). Phase 2 updates `producer/`, Pydantic
models, and fixtures directly to emit the three values above (with
`_source_id`); the gateway strictly validates that three-value contract without
legacy remapping.

Sizing targets:

- **Rapid Dev & Chaos Mode** — 1–2 GB initial seed through a PyArrow Zstd
  Parquet backfill, then a 10k–50k rows/hour trickle.
- **Burn-In Mode (Phase 7 target)** — 10–25 GB seed with a configurable
  simulated clock (`--time-scale 60x`) to exercise partition pruning, Iceberg
  compaction, and drift in hours rather than weeks. This is not a Phase 2
  capability.

## 3. Cross-phase engineering rules

These rules apply to every phase. They are recorded here so later tickets stay
consistent with the Phase 1 foundation.

### Two-tier verification

Every phase adds tests to both tiers:

- **`make verify`** — offline contract and unit tests. Fast, zero network, and
  runnable inside the sandbox.
- **`make verify-infra`** — live-container tests marked with
  `@pytest.mark.infra` and run by a path-filtered `infra-ci.yml` workflow.

A change that touches infrastructure must land with at least one test in each
tier where the behavior can be exercised.

### Compose profiles

Phase 2 organizes `infra/docker-compose.yml` into logical profiles:

- **`storage`** — Garage, Postgres 18, Lakekeeper, and the migrate container.
  This is the Phase 1 stack; Phase 2 wraps those services in the `storage`
  profile.
- **`streaming`** — Redpanda, added in Phase 2.
- **`lineage`** — Marquez (API and web UI), added in Phase 4. Dagster is not
  containerized; it runs from the host `.venv`.

`make infra-up`, `make infra-bootstrap`, and `make verify-infra` take
space-separated profile selection via `INFRA_PROFILES`, defaulting to the
active stack (`INFRA_PROFILES ?= storage streaming` in Phase 2), and an
optional space-separated `SERVICES` subset. Narrow the stack with
`INFRA_PROFILES=storage` or `SERVICES="garage postgres"`. `make infra-down` and
`make infra-reset` always tear down every profile, regardless of
`INFRA_PROFILES`/`SERVICES`; `infra-reset` also removes named volumes.

All services use pinned image tags, `127.0.0.1:` loopback bindings, and
idempotent Python bootstrappers under `infra/`. Bootstrappers are never shell
scripts. `src/canadian_buildings/` never imports `infra/`. The operational
runbook is [`infra/README.md`](../infra/README.md).

### Shared client factory and scoped keys

All downstream phases consume `src/canadian_buildings/lakehouse/`
(`settings.py` and `clients.py`) instead of hand-rolling S3, Iceberg, or DuckDB
configuration.

| Phase / consumer | Scoped keys | Notes |
| --- | --- | --- |
| Phase 2 source ingest — bulk static archives (StatCan ODB/ODA, Toronto CSV) | `landing_rw` and `warehouse_rw` | `landing_rw` caches the archive; the same source ingest loader writes raw Iceberg with `warehouse_rw`. |
| Phase 2 source ingest — paginated ArcGIS REST (Brampton, Kitchener) | `warehouse_rw` | Direct `dlt` writes to `ingest_source.*`; no landing object. |
| Phase 2 transaction stream (consumer) and Phase 3 (SQLMesh/DuckDB) | `warehouse_rw` | No landing or serving access. |
| Phase 6 (LanceDB) and Phase 7 (`.pmtiles`) | `serving_rw` for writes, `warehouse_rw` for reads | LanceDB's Rust `object_store` also needs `AWS_ALLOW_HTTP=true`, path-style access, and region `garage` from the shared settings. |

`RUNTIME_ROLES` defines only `landing_rw`, `warehouse_rw`, and `serving_rw`;
bulk archive loading holds both `landing_rw` and `warehouse_rw`.

### Where `pii: true` tags live

Lakekeeper and Iceberg REST do not provide Unity-Catalog-style native column
tag objects. Column-level `pii: true` tags therefore live in three places, in
order:

1. Pydantic contract models in `src/canadian_buildings/` (the reusable
   validation gateway lives under `src/canadian_buildings/contracts/`),
   exported by `make contracts` to committed `contracts/*.schema.json` with
   `x-pii: true`;
2. Iceberg table properties (`pii: true`);
3. OpenLineage dataset facets in Marquez.

The handoff is split by phase:

1. **Phase 2** writes `pii: true` from the Pydantic contract metadata into
   **Iceberg table properties**.
2. **Phase 4** emits those properties as **OpenLineage dataset facets** into
   Marquez.
3. **Phase 5** queries the Marquez facets to drive erasure.

Phase 2 must not invent a separate tag store. `x-pii: true` is the JSON Schema
annotation; `pii: true` is the Iceberg/OpenLineage tag written from it.

### Contract and config layout

- Runtime ingestion and contract code lives under `src/canadian_buildings/`
  (`ingest/` for adapters and the transactions consumer, `contracts/` for the shared
  validation gateway).
- `ingestion/config/` is YAML-only:
  [`http_defaults.yaml`](../ingestion/config/http_defaults.yaml),
  [`federal_sources.yaml`](../ingestion/config/federal_sources.yaml), and
  [`cities.yaml`](../ingestion/config/cities.yaml).
- Pydantic models are the single source of truth. `make contracts` regenerates
  the committed `contracts/*.schema.json`; do not hand-edit those files.

### Stable external identifiers

These identifiers are written into Kafka, Iceberg, and dlt state. They are
frozen at the first real write; before that a rename is still allowed, but it
is a reviewed ticket, not a drive-by edit.

The first real write is the first real source object written to `landing/` or
`serving/`, the first `_data_origin=real` row written to a raw source table in
`warehouse/`, or the first message published to (or pass/DLQ row or
consumer-group offset committed from) `property_transactions` on a
non-disposable broker/environment. Disposable local Compose stacks running
synthetic or chaos data do not trigger the freeze (`property_transactions` is a
synthetic/chaos stream, not `_data_origin=real`).

| Identifier | Frozen value | Home |
| --- | --- | --- |
| Kafka topic | `property_transactions` | `src/canadian_buildings/streaming/settings.py:26` (`PROPERTY_TRANSACTIONS_TOPIC`), `producer/stream.py:26` (`DEFAULT_TOPIC`) |
| Consumer group | `canadian-buildings-transactions` | `src/canadian_buildings/streaming/settings.py:30` (`CONSUMER_GROUP_DEFAULT`; freeze note `:27-29`), `.env.example:34` (`STREAMING_CONSUMER_GROUP`) |
| Raw-source namespace | `ingest_source` | `src/canadian_buildings/ingest/iceberg_destination.py:34` (`INGEST_NAMESPACE`) |
| Transaction namespace | `ingest_transactions` | `src/canadian_buildings/ingest/transactions/schemas.py:34` (`NAMESPACE`) |
| Municipal raw tables | `toronto_permits_raw`, `brampton_permits_raw`, `kitchener_permits_raw` | `src/canadian_buildings/ingest/municipal/common.py:8-10` (`municipal_table_name`), `ingestion/config/cities.yaml:4` (`toronto`), `ingestion/config/cities.yaml:48` (`brampton`), `ingestion/config/cities.yaml:83` (`kitchener`); editing a `city_slug` renames the frozen table |
| Federal raw tables | `statcan_odb_raw`, `statcan_oda_raw` | `src/canadian_buildings/ingest/statcan/common.py:15-16` (`TABLES`) |
| Pass table | `property_transactions` | `src/canadian_buildings/ingest/transactions/schemas.py:35` (`PASS_TABLE_NAME`) |
| DLQ table | `dlq_property_transactions` | `src/canadian_buildings/ingest/transactions/schemas.py:36` (`DLQ_TABLE_NAME`) |
| Envelope columns | `_ingested_at`, `_source_url`, `_source_id`, `_batch_id`, `_city`, `_data_origin` | `src/canadian_buildings/ingest/envelope.py:23-32` (`ENVELOPE_FIELDS`) |
| `_data_origin` values | `real`, `synthetic`, `chaos` | `src/canadian_buildings/config/provenance.py:11` (`DataOrigin`) |
| Non-real `_source_id` values | `producer_stream`, `producer_backfill`, `chaos_injector`, `synthetic_fixture` | `producer/generator.py:19-20` (`SOURCE_ID_STREAM`, `SOURCE_ID_BACKFILL`), `producer/chaos.py:23` (`CHAOS_SOURCE_ID`), `src/canadian_buildings/ingest/transactions/cli.py:61-63` (`STREAM_SOURCE_ID`, `BACKFILL_SOURCE_ID`, `OFFLINE_SOURCE_ID`) |
| Buckets | `landing`, `warehouse`, `serving` | `src/canadian_buildings/lakehouse/settings.py:30-32` (`BUCKET_LANDING`, `BUCKET_WAREHOUSE`, `BUCKET_SERVING`) |
| Scoped roles | `landing_rw`, `warehouse_rw`, `serving_rw` | `src/canadian_buildings/lakehouse/settings.py:57` (`RUNTIME_ROLES`) |
| Catalog name | `warehouse` | `src/canadian_buildings/lakehouse/settings.py:240` (`LAKEHOUSE_CATALOG_WAREHOUSE` default), `src/canadian_buildings/lakehouse/settings.py:31` (`BUCKET_WAREHOUSE` literal), `.env.example:28` (`LAKEHOUSE_CATALOG_WAREHOUSE`) |
| Contract version | `property_transactions.v1` | `src/canadian_buildings/contracts/dlq.py:14-15` (`CONTRACT_VERSION`) |
| dlt destination | `lakekeeper_iceberg_raw` | `src/canadian_buildings/ingest/iceberg_destination.py:38` (`_DESTINATION_NAME`) |
| dlt pipeline names | `source_<source_id>` | `src/canadian_buildings/ingest/runner.py:254` (`pipeline_name=f"source_{spec.source_id}"`) |
| dlt state root | `CANADIAN_BUILDINGS_PIPELINES_DIR` | `src/canadian_buildings/ingest/iceberg_destination.py:35` (`PIPELINES_DIR_ENV`) |

`src/canadian_buildings/ingest/transactions/cli.py:61-63` mirrors the `producer/`
literals because `src/` may not import `producer/`. Real `_source_id` values
(see the §2 provenance table and `ingestion/config/*.yaml`) follow the same rule:
they populate both `_source_id` and the `source_<source_id>` dlt pipeline name,
so renaming one is a migration.

`BUCKET_WAREHOUSE` (`src/canadian_buildings/lakehouse/settings.py:31`) supplies
the default for `LAKEHOUSE_CATALOG_WAREHOUSE`
(`src/canadian_buildings/lakehouse/settings.py:240`), so renaming the
`warehouse` bucket also changes default catalog resolution unless
`LAKEHOUSE_CATALOG_WAREHOUSE` is set explicitly or the coupling is removed.

**Change rule.** After the first real write, changing any value in this table
needs a migration ticket that names the mechanism — such as:

- **Iceberg namespace or table:** catalog/table rewrite and reader swap.
- **Kafka topic or consumer group:** dual-write/drain, or a consumer-group
  offset reset.
- **Bucket:** object copy plus rewriting embedded Iceberg `s3://`
  metadata/manifest paths (or recreating/rewriting tables into the new bucket)
  and updating Lakekeeper/client settings before retiring the old bucket;
  re-registering a table pointer alone does not rewrite internal `s3://`
  manifest URIs.
- **Scoped role:** IAM/policy creation, credential/secret cutover (including
  Lakekeeper warehouse credentials for `warehouse_rw`), and old-role revocation;
  no S3 object copy.
- **Catalog name:** Lakekeeper catalog registration and client-setting cutover;
  no S3 object copy.
- **dlt destination, pipeline, or state root:** dlt state migration or
  re-pointing; renaming a pipeline orphans its state.

Every migration ticket names its rollback path. A pull request that edits a
constant and this table together is not a migration. This table is authoritative
over the §2 provenance examples for `_data_origin` and non-real `_source_id`
values; `ingestion/config/*.yaml` is authoritative for real `_source_id` values.

## 4. Phase 0 — Repository hygiene, city discovery, and dev bootstrap

### Stack

Single monorepo (GitHub plus GitHub Projects), one `uv.lock`, two environments,
a pre-commit secret scanner (`betterleaks`), and OpenRouter with Zero Data
Retention (ZDR) enabled.

The two environments are the host `.venv` (`make host-venv`, used for live
infrastructure, bootstrap, and runtime) and the isolated `sbx` container
`/opt/venv`. The sandbox environment is explicitly a temporary dev harness
slated for extraction into its own repository.

### Build

- Keep `contracts/`, `ingestion/config/`, `sqlmesh/`, `orchestration/`,
  `rag_eval/`, and `infra/` in one repository so cross-layer PRs stay atomic.
  Runtime ingestion and contract code lives under `src/canadian_buildings/`
  (`ingest/`, `contracts/`); `ingestion/config/` is YAML-only.
- Isolate the synthetic generator and `chaos.py` inside a top-level
  `producer/` directory with dedicated GitHub Actions path filters
  (`paths: ['producer/**']`).
- Make the first commit a security and public-hygiene commit: `.gitignore`
  blocking raw volumes, `data/`, `*.parquet`, `*.duckdb`, and `.env`;
  `.env.example`; and `betterleaks` configured before any real data is pulled.
- Lock the OpenRouter account to ZDR with prompt and completion logging
  disabled.
- Commit unmistakably fabricated fixtures (`123 Fake Street`, `X0X 0X0`, Lake
  Ontario coordinates) and support `USE_FIXTURES=true` so CI and reviewers can
  run the stack with zero external network calls. The `--offline` CLI flag
  lands in Phase 2 with the ingestion adapters.
- Document OGL attribution and the zero-real-PII guarantee in `README.md`.
- Run a brief city exploration and record the result in `cities.yaml`. Verify
  overlap across StatCan ODB, StatCan ODA, and two or three municipal permit
  APIs: Toronto (CKAN static CSV), Brampton (ArcGIS REST GeoJSON), and
  Kitchener (ArcGIS REST GeoJSON).
- Configure `cities.yaml` with `APP_USER_AGENT`, 0.5–1 s pagination rate
  limits, exponential backoff, ETag/Last-Modified caching, per-city fault
  isolation, and licence metadata (`license_name`, `license_url`,
  `attribution_text`) that flows into the Phase 3
  `mart_analytics.dim_data_sources` materialization.

### Interfaces and dependencies

Phase 0 produces the config models, generated JSON Schemas, offline fixtures,
and producer contract that every later phase consumes. Pydantic models are the
source of truth; `make contracts` regenerates the committed JSON Schemas. Phase
0 has no runtime dependency on the storage or compute stack.

### Exit criteria

- `make verify` passes with `USE_FIXTURES=true` and no network access.
- City overlap is confirmed and encoded in `cities.yaml`.
- No secret or real personal data exists in Git history.
- `producer/` is isolated by path filters and by import boundary tests.

**Why this order:** it prevents accidental PII or secret leaks into permanent
Git history and lets the scrubbing rules be tested against schema-accurate
fixtures before any live municipal feed is touched.

## 5. Phase 1 — Storage and catalog foundation (complete)

### Stack

Garage (lightweight S3-compatible object store), Apache Iceberg, Lakekeeper
(Rust Iceberg REST catalog), and a shared Postgres 18 instance with
`catalog_db`, `dagster_db`, and `marquez_db`.

**Landed:** Garage `v2.6.0`, Postgres `18.7`, Lakekeeper `v0.15.2`, the three
canonical buckets, idempotent Garage and Lakekeeper bootstraps, runtime
lakehouse clients, `make verify-infra`, and `infra-ci.yml`. The operational
runbook is [`infra/README.md`](../infra/README.md).

### Build

- Mount the Postgres 18 volume at `/var/lib/postgresql` and create explicit
  per-service non-superuser `OWNER` roles (`lakekeeper`, `dagster`, `marquez`)
  so Postgres 15+ public-schema permissions work out of the box. This also
  protects Marquez's older Flyway in Phase 4.
- Configure Lakekeeper with `remote-signing-enabled: false`,
  `sts-enabled: false`, and a non-AWS region (`garage`). Without these,
  DuckDB breaks on Lakekeeper's default remote signing and AWS partition
  detection.
- Partition Garage into three buckets with separate lifecycle
  responsibilities:
    - **`landing`** (no Iceberg) — bulk static archives and raw downloads
      (StatCan ODB/ODA, Toronto CSV, JSON, GPKG) cached with
      `ETag`/`Last-Modified` and a 30-day S3 lifecycle expiration rule using
      Garage's `<Filter>` XML syntax.
    - **`warehouse`** (Iceberg and Lakekeeper only) — zero bucket-level TTLs.
      All tabular datasets communicate through the Lakekeeper REST API,
      committing atomic Iceberg snapshots with ACID transactions, time travel,
      and positional deletes.
    - **`serving`** (no Iceberg) — non-tabular AI and GIS serving artifacts:
      LanceDB vector tables and future `.pmtiles` or GeoParquet map assets.
- Documented SeaweedFS portability rules in
  [`infra/README.md`](../infra/README.md):
    - use the vendor-neutral local hostname `127.0.0.1 s3.local` in
      `/etc/hosts` and Docker Compose to avoid container-versus-host
      split-brain;
    - lock the canonical bucket names (`landing`, `warehouse`, `serving`) so
      `s3://warehouse/...` manifests need no rewrite if migrated with `rclone`;
    - enforce `s3.path-style-access = true` across Lakekeeper, DuckDB,
      PyIceberg, and LanceDB;
    - avoid S3 bucket versioning and AWS STS credential vending. Rely on
      Iceberg snapshot versioning and three bucket-scoped non-owner keys
      (`warehouse_rw`, `landing_rw`, `serving_rw`) plus an ephemeral
      `bootstrap_lifecycle` key pattern;
    - bind host ports to loopback only (`127.0.0.1:`) and use local
      `allowall` Lakekeeper auth.

### Interfaces and dependencies

The S3 endpoint, Lakekeeper REST endpoint, and Postgres roles are the shared
interfaces for all later phases. The host `.venv` (`make host-venv`) runs the
bootstraps and live tier; the `sbx` `/opt/venv` runs the offline gate. Phase 1
landed the same services that Phase 2 wraps in the `storage` profile and stays
under roughly 400 MB idle RAM.

### Exit criteria

All Phase 1 exit criteria are met:

- `make infra-up` brings Garage, Postgres 18, and Lakekeeper to a healthy
  state. Phase 2 keeps this behavior under `make infra-up` and wraps those
  services in the `storage` profile with `INFRA_PROFILES`/`SERVICES` options.
- A PyIceberg smoke test creates a namespace and table, commits rows, and reads
  snapshot metadata back through Lakekeeper.
- DuckDB reads the same table through the Iceberg REST extension, proving the
  `remote-signing-enabled: false` and region `garage` settings.
- The `landing` bucket has a 30-day expiration rule; `warehouse` and `serving`
  have none.
- `infra/README.md` records the SeaweedFS migration rules.
- `make verify-infra` and `infra-ci.yml` pass, proving scoped S3 key
  boundaries, Postgres 18 per-role `public` schema isolation, and the PyIceberg
  write to DuckDB read round-trip.

**Why this order:** it establishes immutable, catalog-governed state on local
object storage with a config-only path to SeaweedFS or cloud S3 later.

## 6. Phase 2 — Source ingest, transaction stream, and the shift-left contract gateway

### Stack

Python 3.14 and Apache 2.0 OSS `dlt` municipal adapters (bulk static archive,
CKAN static CSV, ArcGIS REST), Redpanda (`--memory 512M`), Pydantic contracts
exported to JSON Schema, and a quarantine/DLQ Iceberg table. `dlt` is the OSS
package only, never the commercially licensed dltHub standalone `iceberg`
destination toolkit.

### Build

Split ingestion strictly by producer ownership.

**Source ingest — external municipal and StatCan feeds (batch, raw,
schema-on-read).** Adapters handle protocol transport, rate limiting, and
pagination only. They perform zero column renaming and zero business logic.
`dlt` uses `naming="direct"` and append-only writes with schema evolution
enabled. The transport split is:

- **Bulk static archives** — StatCan ODB/ODA and Toronto Active/Cleared CSV
  download with conditional `ETag`/`Last-Modified`, cache in `landing/`
  (`landing_rw`), then load raw Iceberg with `warehouse_rw`.
- **Paginated REST** — Brampton and Kitchener ArcGIS pages write directly via
  `dlt` into `ingest_source.*` with `warehouse_rw`; there is no per-page
  landing object.

Raw tables are `ingest_source.<city>_permits_raw`,
`ingest_source.statcan_odb_raw`, and `ingest_source.statcan_oda_raw`.
ODB unions all Ontario shards before `csduid` filtering; raw `id` remains `id`
and is aliased to `odb_id` in Phase 3; the upstream `source_id` column is
preserved and is distinct from the `_source_id` envelope. ODB geometry is stored
as `geom_wkt` WKT text (`MULTIPOLYGON Z`, EPSG:3347), converted with a Python
GIS dependency pinned in `uv.lock` rather than a runtime DuckDB `spatial`
extension download. Each row carries `_ingested_at`, `_source_url`,
`_source_id`, `_batch_id`, `_city`, and `_data_origin`. Raw writes are
at-least-once and append-only; Phase 3 dedups and performs idempotent `MERGE`.
A per-city failure must not abort other cities (`fault_isolation`).

**Transaction stream — internal `property_transactions` (shift-left through
Redpanda).** `producer/` stays strictly isolated
(`ALLOWED_IMPORTS["producer"] = frozenset()`). `--mode backfill` writes raw
Zstd Parquet files for the historical seed; `--mode stream` publishes raw JSON
events to Redpanda, including `--chaos bad-schema` payloads. The transactions
consumer under `src/canadian_buildings/ingest/` reads both the Redpanda stream
and the backfill Parquet and routes both through the shared validation gateway
under `src/canadian_buildings/contracts/`. It commits valid rows to
`ingest_transactions.property_transactions` and invalid rows to
`ingest_transactions.dlq_property_transactions` without halting.

The gateway validates against the Pydantic contract. `make contracts` exports
that model to `contracts/*.schema.json`, and the model is the single source of
truth. `x-pii: true` is declared with
`Field(json_schema_extra={"x-pii": True})` and
written into Iceberg table properties as `pii: true`; there is no separate tag
store. Semantic constraints cover `sale_price_cad >= 0`,
`0 < ownership_pct <= 100`, and grantee ownership-split sum validation through
`@model_validator`.

The initial PII surface is `owner_id`, `grantors[].name`, `grantees[].name`,
and `grantees[].email`. All four are statically tagged `x-pii: true`; static
column-level tags cannot toggle per row, so every party name stays confined
pre-wall. `phone`, `mailing_address`, and `tax_roll_id` are deferred to a later
schema-migration exercise.

The PII tag placement rule from section 3 applies here: tags move from the
Pydantic contract to Iceberg table properties to OpenLineage facets.

Scoped keys: bulk source ingest uses `landing_rw` and `warehouse_rw`; direct
ArcGIS source ingest and the transaction stream use `warehouse_rw` only.

**Feasibility spike before cutting source ingest tickets.** Run the Phase 2 spike in
section 12: Apache 2.0 OSS `dlt` on Python 3.14 against Lakekeeper/Garage, with
`naming="direct"`, schema evolution, and DuckDB read-back. See section 12 for
the pass/fail and fallback.

### Interfaces and dependencies

Source ingest depends on the Phase 0 city config and fixtures. The transaction
stream depends on the `property_transactions` contract and the Phase 0 producer.
Both depend on the Phase 1 landing and warehouse buckets. The `streaming` profile
is enabled with `make infra-up INFRA_PROFILES="storage streaming"`; `INFRA_PROFILES`
defaults to the active stack and can be narrowed with `INFRA_PROFILES=storage`
or `SERVICES=...`.

### Exit criteria

- The `dlt` + Python 3.14 + Lakekeeper spike is documented with its pass/fail
  result and fallback.
- Source ingest raw tables use `naming="direct"` and
  `statcan_odb_raw.geom_wkt` is present and readable as WKT text.
- Nested `property_transactions` events exercise unannounced schema breaks and
  land in the DLQ without stopping ingestion.
- Raw multi-city permit schemas prove that portal quirks never drop historical
  payloads.
- Contract pass and fail paths are covered by offline tests, with a live
  Redpanda path behind `make verify-infra`.

**Why this order:** the two tracks separate producer ownership. External quirks
are tolerated at the raw layer while the internal stream is held to a strict
contract.

## 7. Phase 3 — AST-aware transformation, spatial resolution, and virtual environments

### Stack

Stateless embedded compute (DuckDB with the spatial and h3 extensions),
SQLMesh, and GitHub Actions CI.

### Build

- **Canonical normalization and PII scrubbing (raw to Core).** Per-city
  staging models (`stg_permits_<city>`) normalize idiosyncratic column names,
  date formats, and status codes into canonical `core_spatial` models while
  stripping real municipal PII (`BUILDER_NAME`, exact street addresses).
- **ODA-first spatial resolution.** Permits without native coordinates join
  StatCan ODA on normalized street components to obtain `(lon, lat)` points.
  Feeds with native geometry pass straight through. Points reproject to
  EPSG:3347 with `ST_Transform`; ODB raw geometry is parsed with
  `ST_GeomFromText(geom_wkt)` and `ST_Force2D` for 2D outputs, reserving CRS
  strings for `ST_Transform`. Join ODB polygons using
  `ST_Contains(odb.geom, pt)`, with a 15 m `ST_DWithin` proximity fallback.
  Record `_match_method` (`spatial_contains`, `spatial_buffer_15m`,
  `unmatched_greenfield`) and derive `footprint_m2 = ST_Area(geom)`.
- **Temporal and selective materialization.** Materialize heavy core tables
  incrementally (`INCREMENTAL_BY_TIME_RANGE` and `SCD_TYPE_2`):
  `core_spatial.dim_buildings`, `core_spatial.fct_permit_lifecycle` (with
  explicit `valid_from`/`valid_to` and `application_date` → `completed_date`
  intervals for time-slider scrubbing), and
  `core_spatial.dim_ownership_history` (de-identified through
  `owner_entity_sk`). Materialize `mart_analytics.dim_data_sources` in Phase 3
  from the Phase 0 licence/attribution config; keep the other initial
  `mart_analytics` views (municipal, ward, and CSD rollups; redevelopment and
  flip velocity; capital improvement ratio) as virtual SQLMesh VIEWs unless
  latency requires caching.
- **Deferred cross-archetype permit queueing.** A `CLOSED` transfer may queue a
  follow-up synthetic permit on the same `odb_id` 15–60 simulated days later;
  implement this in Phase 3 after the Core permit lifecycle exists.
- **Zero-copy virtual CI/CD.** On every pull request, GitHub Actions uses
  SQLMesh's AST parser to create a Virtual Data Environment. It materializes
  only modified models, points unmodified upstream tables at production
  Iceberg snapshots, runs SQL unit tests against synthetic fixtures, posts a
  dev-versus-prod diff in the PR, and promotes through a sub-second catalog
  pointer swap on merge.
- **Feasibility spike before cutting Phase 3 tickets.** Run a one-hour spike
  to confirm that SQLMesh on DuckDB can write Iceberg tables through
  Lakekeeper (`MERGE`, `SCD_TYPE_2`, incremental time ranges), create virtual
  `mart_analytics` VIEWs, and perform virtual-environment catalog pointer
  swaps. See section 12 for the fallback.

Scoped keys: `warehouse_rw` only.

### Interfaces and dependencies

Phase 3 reads the raw Iceberg tables from Phase 2 and writes the materialized
Core and virtual mart layers. It depends on the Phase 1 Lakekeeper catalog and
on the Phase 0 contracts and fixtures.

### Exit criteria

- The feasibility spike is documented, including the chosen write path.
- Staging and Core models pass SQL unit tests on synthetic fixtures.
- `mart_analytics.dim_data_sources` is materialized from the Phase 0 config.
- The deferred permit-queueing simulation is implemented after the Core permit
  lifecycle exists.
- The virtual environment produces a dev-versus-prod diff without copying
  unmodified upstream tables.
- The privacy assertions that guard the Core boundary pass, and an intentional
  leak fixture fails.

**Why this order:** transformation and CI are the gate that must exist before
orchestration and observability can observe anything meaningful.

## 8. Phase 4 — Asset-based orchestration and the OpenLineage spine

### Stack

Dagster (`dagster dev`) and OpenLineage feeding Marquez.

### Build

- Dynamically generate software-defined assets per city from `cities.yaml`,
  alongside `property_transactions` stream consumers, SQLMesh models, and
  downstream AI and serving assets.
- Configure Dagster, ingestion workers, and SQLMesh to emit OpenLineage JSON
  events (`RunEvent`, `DatasetEvent`, `JobEvent`) into Marquez, including
  custom `_data_origin` provenance facets and column-level `pii: true` tags
  sourced from Iceberg table properties.
- Schedule periodic Iceberg maintenance assets on the `warehouse` bucket:
  small-file compaction (`rewrite_data_files`) and snapshot expiration.
- Add the `lineage` Compose profile for Marquez (API and web UI). Enable it with
  `make infra-up INFRA_PROFILES="storage streaming lineage"` (or add `lineage`
  to the active `INFRA_PROFILES` list). Run `dagster dev` from the host `.venv`,
  pointed at `127.0.0.1:5432/dagster_db` and the Marquez API at
  `127.0.0.1:5000`.
- Verify on first boot that Marquez's bundled Flyway 8.5.13 and Postgres JDBC
  driver accept Postgres 18. The explicit `OWNER` role on `marquez_db` solves
  the Postgres 15+ public-schema permission break; the Flyway check is a
  separate one-line confirmation.

Scoped keys: `warehouse_rw` for maintenance assets.

### Interfaces and dependencies

Phase 4 observes the Phase 2 ingestion and Phase 3 transformation assets. It
depends on the Phase 1 Postgres roles and on the `pii: true` Iceberg table
properties written in Phase 2.

### Exit criteria

- Marquez shows run, job, and dataset lineage for ingestion, transformation,
  and maintenance assets.
- A column-level blast-radius query can list downstream models for a field.
- Compaction and snapshot-expiration assets run on schedule.
- Marquez boots cleanly against Postgres 18 with the Flyway version confirmed.

**Why this order:** live column-level blast-radius analysis is what lets the
team query impact before deprecating a field or running a compliance sweep.

## 9. Phase 5 — Runtime observability and tag-driven privacy

### Stack

Soda Core (in-process Python checks) and a tag-driven compliance and erasure
workflow.

### Build

- **Statistical and domain monitors.** Attach post-materialization Soda checks
  as Dagster asset checks that emit quality facets into Marquez. Monitor
  row-count anomalies, null spikes, construction-cost distribution shifts, and
  spatial match-rate drift. Alert when unmatched rates spike on
  `INTERIOR_ALTERATIONS` permits while tolerating unmatched New Building
  greenfield permits.
- **Leak-prevention gate (real and synthetic).** Soda assertions guard the
  boundary into `core_spatial` and `mart_analytics`. They fail fast if any
  column tagged `pii: true`, or any raw street-address or `BUILDER_NAME`
  pattern, appears downstream. Validate the gate with intentional test-fixture
  leak injections in CI and chaos runs rather than routing synthetic PII into
  general analytics.
- **Tag-driven automated erasure.** A governance asset accepts an `owner_id`
  (simulating a deletion request), queries the OpenLineage API for every
  restricted ingestion or vault table carrying that `pii: true` tag, and
  executes Iceberg row-level positional deletes. De-identified aggregate
  metrics remain intact. Phase 6 extends the same workflow to the LanceDB
  metadata purge.

Scoped keys: `warehouse_rw` for Iceberg positional deletes. Add `serving_rw`
when Phase 6 wires the LanceDB metadata purge.

### Interfaces and dependencies

Phase 5 consumes the lineage facets from Phase 4 and the tags from Phase 2. It
guards the Phase 3 Core and mart boundaries.

### Exit criteria

- Soda checks run as Dagster asset checks and surface quality facets in
  Marquez.
- The leak fixture fails the privacy assertion and blocks promotion.
- The erasure asset removes the requested `owner_id` rows across every tagged
  table without breaking aggregate metrics.

**Why this order:** runtime checks and erasure need lineage and tags to exist
before they can enforce anything.

## 10. Phase 6 — Unstructured AI/RAG and semantic evaluation

### Stack

PII redaction pass, document chunker, local embedder (`bge-small`), LanceDB
(writing to the `serving` bucket), and an automated evaluation gate (Ragas or
Promptfoo through OpenRouter ZDR).

### Build

- Trigger the RAG asset from Dagster only when both unstructured sources (real
  permit `DESCRIPTION` text and synthetic `deed_covenants_or_notes`) and the
  `core_spatial` Iceberg snapshots advance.
- **Zero-PII embedding pipeline.** Scrub free-text descriptions for street
  addresses and contractor names before chunking. Attach de-identified
  structured metadata: `permit_id`, `odb_id`, `csdname`, `status`, `work_type`,
  `cost_bracket`, `footprint_m2_bucket`, and `valid_from`/`valid_to`. Write
  versioned embeddings to LanceDB in `serving/`.
- **AI promotion gate.** Before promoting a new LanceDB index version to the
  production alias, run a fixed golden set of 20 queries (for example,
  "active residential multiplex conversions over $500k") and verify that
  Context Recall and Faithfulness meet threshold. Also test state
  synchronization when a permit shifts from `ACTIVE` to `COMPLETED` or
  `CANCELED`.

Scoped keys: `serving_rw` for writes and `warehouse_rw` for reads. LanceDB's
Rust `object_store` requires `AWS_ALLOW_HTTP=true`, path-style access, and
region `garage` from the shared settings.

### Interfaces and dependencies

Phase 6 reads the de-identified Core tables and both text sources. It writes
only to `serving/` and cannot widen the PII blast radius.

### Exit criteria

- The RAG asset runs only on source advancement.
- The golden query set meets Context Recall and Faithfulness thresholds.
- A stale or off-domain index fails the gate and cannot take the production
  alias.

**Why this order:** the vector leg depends on stable Core tables, scrubbed
text, and the lineage and evaluation patterns already in place.

## 11. Phase 7 — Semantic layer, FinOps, chaos GameDay, and the map

### Stack

Boring Semantic Layer (BSL) with declarative YAML over Ibis/DuckDB (MCP-ready),
a FinOps telemetry logger, the `chaos.py` CLI, and the map serving layer (H3
plus a `.pmtiles` stretch goal).

### Build

- **Semantic layer (Cube-portable).** Define dimensions, metrics
  (`redevelopment_penetration_pct`, `flip_velocity_days`,
  `greenfield_builds_count`), and time grains declaratively in BSL YAML on top
  of `mart_analytics` views. Keep complex joins and business logic inside
  SQLMesh rather than custom Python lambdas so a future migration to Cube
  stays a YAML-to-YAML lift. Expose BSL through MCP so an LLM can safely query
  aggregated area metrics and permit timelines with zero PII exposure.
- **FinOps telemetry.** Harvest execution duration, bytes scanned, and
  OpenRouter evaluation token counts from OpenLineage `RunEvent`s into a
  `system_finops` Iceberg table to track cost and compute per data asset.
- **Chaos GameDay CLI (`producer/chaos.py`).** Prove end-to-end resilience
  with five explicit failure flags:
    - `--break-schema` — mutate a nested `property_transactions` field type and
      confirm the event is quarantined to the Iceberg DLQ without halting
      ingestion.
    - `--spike-nulls` — corrupt spatial or cost columns and confirm the Soda
      observability monitor flags drift in Marquez and blocks promotion.
    - `--inject-pii-leak` — run an intentional fixture that pushes
      `BUILDER_NAME` or unmasked grantee PII toward Core and confirm the
      fail-fast privacy assertion blocks deployment.
    - `--drift-text-topic` — inject off-domain noise into unstructured payloads
      and confirm the Phase 6 evaluation gate fails recall/faithfulness and
      rejects LanceDB alias promotion.
    - `--gdpr-erase` — trigger OpenLineage-guided positional deletes for a
      synthetic `owner_id` across every `pii: true`-tagged table.
- **Burn-in mode (`--time-scale 60x`).** Deferred from Phase 2: run the
  10–25 GB seed with a simulated clock to exercise partition pruning, Iceberg
  compaction, and drift in hours rather than weeks.
- **Map evolution.**
    - **v1 target** — municipal, ward, and CSD rollups plus time-grain rollups,
      and de-identified building and permit lifecycle marts. These drive the
      initial charts, area tables, and dynamic OGL attribution footers from
      `dim_data_sources`.
    - **v1.1 stretch** — materialize DuckDB H3 hexagonal grid rollups
      (resolution 8–9) for zoomed-out redevelopment heatmaps. Export
      de-identified ODB polygons and permit points with Unix epoch
      `start_ts`/`end_ts` properties to `.pmtiles` (through tippecanoe or
      ogr2ogr) in the `serving` bucket. MapLibre GL JS or Deck.gl filters
      timestamps directly on the GPU for 60 FPS forward and backward scrubbing,
      with a max-zoom and synthetic-fixture guardrail if the map is ever exposed
      publicly.

Scoped keys: `serving_rw` for writes and `warehouse_rw` for reads.

### Interfaces and dependencies

Phase 7 consumes the marts from Phase 3, the lineage and FinOps events from
Phase 4, and the serving bucket from Phase 1. The chaos flags exercise Phases
2 through 6 end to end.

### Exit criteria

- The semantic layer answers aggregated area and timeline queries through MCP.
- `system_finops` is populated from real run events.
- All five chaos flags produce the expected observable failure and recovery.
- Burn-in mode (`--time-scale 60x`) completes against the full stack.
- The v1 marts feed the initial map and attribution footer.

**Why this order:** it consumes a stable Core, a working lineage spine, and
proven privacy and evaluation gates.

## 12. Technical watch-outs

### Phase 2: dlt, Python 3.14, and Lakekeeper

**Spike result: passed, via the custom destination.** Apache 2.0 OSS `dlt`
1.33.0 runs on the locked Python 3.14 interpreter, and `make lock`,
`make host-venv`, and `make sbx-new` all succeed with it. The verified source ingest
write path is the thin custom `@dlt.destination` backed by
`get_iceberg_catalog()` from `src/canadian_buildings/lakehouse/`. The OSS
`filesystem(table_format="iceberg")` candidate was eliminated before any code
was written: `dlt[filesystem]` pulls `s3fs` -> `aiobotocore`, whose latest
release caps `botocore<1.43.118`, incompatible with the project's `boto3>=1.44`
(`botocore 1.44.18`). The `boto3` pin was not loosened; `dlt` is declared bare
as `dlt>=1,<2`. The licensing boundary is explicit and enforced by
`tests/repo/test_dlt_dependency.py`: use the Apache 2.0 OSS package only, never
the commercially licensed dltHub standalone `iceberg` destination toolkit.

Verified properties of the chosen path:

- **Naming.** dlt 1.33 has no `dlt.pipeline(naming=...)`; naming is configured
  on the destination as `naming_convention="direct"`, alongside
  `skip_dlt_columns_and_tables=True` and `max_table_nesting=0`. Portal headers
  (`PERMIT_NUM`, `ApplicationDate`, `EST_CONST_COST`, `BUILDER_NAME`,
  `street_no`) are written and read back byte-for-byte through Iceberg and
  DuckDB, with no `snake_case` renaming.
- **Flat records.** A nested value stays in the parent table as a JSON text
  column; no `permits_verbatim__nested` child table is created. With
  `loader_file_format="parquet"` the destination receives a
  `pyarrow.RecordBatch` per batch, not a list of dicts.
- **No dlt bookkeeping in raw tables.** `skip_dlt_columns_and_tables=True`
  keeps `_dlt_id`/`_dlt_load_id` and the `_dlt_loads`, `_dlt_version`, and
  `_dlt_pipeline_state` tables out of the destination; they exist only in
  dlt's local schema.
- **Schema evolution.** A second load with an appended column evolves the
  Iceberg table through `update_schema().union_by_name(...)`; earlier rows stay
  readable with a null in the new column.
- **Credentials and addressing.** Only `warehouse_rw` is used, with
  `s3.path-style-access=true`, `s3.force-virtual-addressing=false`,
  `s3.resolve-region=false`, endpoint `http://s3.local:3900`, and region
  `garage`. No landing or serving key appears in the catalog properties, logs,
  or dlt pipeline state.
- **Telemetry.** `RUNTIME__DLTHUB_TELEMETRY=false` is required. Left at its
  default, dlt posts to `telemetry.scalevector.ai`; the live test asserts that
  endpoint never appears in captured logs.
- **Retries.** dlt retries a failing load job five times and can leave a
  partially loaded package, so a failed run leaves a namespace that the test's
  `finally` purge removes before the next attempt.

Coverage: `tests/infra/test_dlt_naming.py` proves naming, flat records, and
evolution offline inside `make verify`;
`tests/infra/live/test_dlt_write_path.py` proves the Lakekeeper/Garage write,
schema evolution, and the `get_duckdb_connection()` read-back under
`make verify-infra`.

The fallback was not needed and remains the documented escape hatch: use `dlt`
for transport only and commit raw Iceberg with PyIceberg/Arrow, or stage
Parquet locally / in `landing/` and append it into `warehouse/` via
PyIceberg/Arrow (never registering `landing/` object paths in Iceberg
metadata, since `landing/` has a 30-day TTL and `warehouse_rw` has no landing
access).

ODB GPKG → `geom_wkt` conversion uses a Python GIS dependency pinned in
`uv.lock` so `/opt/venv` stays offline and hermetic; do not rely on a runtime
DuckDB `spatial` extension download. `dlt` is a reviewed
`pyproject.toml`/`uv.lock` dependency resolved with `make lock`; the sandbox
never installs packages at runtime. The spike excludes full-volume throughput
benchmarking (handled in the StatCan adapter and Phase 7 burn-in) and DuckDB
spatial extension verification (Phase 3).

### Phase 3: SQLMesh, DuckDB, and Lakekeeper

Phase 1 proves that PyIceberg can write and DuckDB can read through the
Lakekeeper REST catalog. Phase 3 assumes that SQLMesh on DuckDB can also write
Iceberg tables (`MERGE`, `SCD_TYPE_2`, incremental time ranges), create virtual
`mart_analytics` VIEWs, and run zero-copy Virtual Data Environment catalog
pointer swaps against Lakekeeper.

DuckDB's Iceberg extension and SQLMesh's DuckDB adapter have historically had
sharp edges around Iceberg REST writes, views (Iceberg view support versus
DuckDB native views), and SQLMesh virtual environment swaps. Keep the Phase 3
goal as written, but run the one-hour feasibility spike before cutting Phase 3
tickets.

If the spike shows that the direct path is not seamless, use the fallback that
is already available:

1. DuckDB reads Iceberg from Lakekeeper.
2. SQLMesh transforms in an ephemeral or local DuckDB catalog for virtual
   environments and views.
3. Materialized Core snapshots are committed back to Lakekeeper through
   PyIceberg.

A later move to a Trino, Spark, or supported DuckDB-Iceberg path remains
possible without changing the surrounding architecture.

### Phase 4: Marquez Flyway on Postgres 18

Giving `marquez` an explicit `OWNER` role on `marquez_db` solves the Postgres
15+ public-schema permission break, which is the main failure mode. On the
first Phase 4 boot, still verify that Marquez's bundled Flyway 8.5.13 and
Postgres JDBC driver accept Postgres 18 cleanly. It typically warns rather than
fails, so this is a confirmation step in the first Phase 4 ticket, not a
redesign.

## 13. Architectural shifts and exit hatches

### Embedded compute instead of JVM clusters

Running Spark, JVM Kafka, and DataHub locally burns 16+ GB of RAM while idle.
Garage, Lakekeeper, Redpanda (`--memory 512M`), DuckDB, SQLMesh, Dagster,
Marquez, Soda Core, LanceDB, and BSL run the full eight-phase stack in roughly
3–5 GB of RAM while passing Arrow frames in memory inside the host `.venv`
(locked to one `uv.lock`).

Every boundary uses an open wire standard: Iceberg REST, S3, the Kafka
protocol, and OpenLineage. Production scale is therefore a config swap, not an
architectural rewrite:

| Local component | Production option |
| --- | --- |
| DuckDB | Trino, Snowflake, or Databricks |
| Marquez | DataHub or OpenMetadata |
| Garage | SeaweedFS or AWS S3 |
| BSL | Cube |

### Exploratory (2026–2027): agentic remediation PRs

Once Phase 2 (contracts and DLQ), Phase 3 (SQLMesh AST), and Phase 4
(OpenLineage) are wired together, the system has the context for an autonomous
remediation agent. When an upstream producer adds or renames a non-critical
column and triggers a DLQ or schema-drift alert, an agent could inspect the
quarantined payload, query Marquez for downstream SQLMesh models, open a branch
that updates the contract and SQL AST, run the virtual environment diff in CI,
and submit a ready-to-review pull request.

This is an exploratory pattern for 2026–2027, not a commitment in the current
phases. It is recorded here because the contracts, AST, and lineage work in
Phases 2 through 4 is the prerequisite.

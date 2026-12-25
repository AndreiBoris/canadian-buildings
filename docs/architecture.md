---
doc_authority: intent
---

# Target Architecture

> **Status:** Target design for Phases 2–7. The Phase 1 storage/catalog
> foundation is implemented under [`infra/`](../infra/README.md) and
> [`src/canadian_buildings/lakehouse/`](../src/canadian_buildings/lakehouse/settings.py).
> The phased build plan and cross-phase rules live in [`roadmap.md`](roadmap.md).

## Phase 1 Implemented Boundary

The storage and catalog portion of this diagram is implemented and locally
verified. The compute, orchestration, lineage, and serving components remain
target design.

| Interface | Implemented contract |
| --- | --- |
| Object store | Garage `v2.6.0` at `http://s3.local:3900`; path-style access; region `garage`. |
| Buckets | `landing` for bulk static archives and raw downloads with a 30-day expiration rule; `warehouse` for Iceberg through Lakekeeper; `serving` for AI/GIS artifacts. `warehouse` and `serving` have no bucket TTL, and S3 bucket versioning is not enabled. |
| Catalog | Lakekeeper `v0.15.2` at `http://127.0.0.1:8181/catalog`; local `allowall` authorization; warehouse name `warehouse`. |
| Warehouse credential | Static `warehouse_rw`; `sts-enabled: false`; `remote-signing-enabled: false`; no `key-prefix`. |
| Runtime keys | `RUNTIME_ROLES`: `landing_rw`, `warehouse_rw`, and `serving_rw`, each scoped to one bucket; an ephemeral `bootstrap_lifecycle` owner key exists only during lifecycle mutation. |
| Postgres | `18.7-alpine`; `postgres-data:/var/lib/postgresql`; `lakekeeper`, `dagster`, and `marquez` are non-superuser `OWNER` roles for `catalog_db`, `dagster_db`, and `marquez_db`. |
| Runtime vs. admin | Runtime code lives under `src/canadian_buildings/` (Phase 1: `lakehouse/`; Phase 2 adds `ingest/` and `contracts/`); admin code lives in `infra/`. `infra/` may import `canadian_buildings`; the reverse import is forbidden. |
| Verification | Offline `tests/infra/` runs through `make verify`; host-only live tests run through `make verify-infra`; `.github/workflows/infra-ci.yml` runs the live tier on path-filtered changes. |

## System & Boundary Map

```mermaid
flowchart TB
    %% Styling (high contrast for GitHub Light & Dark modes)
    classDef prod fill:#334155,stroke:#94a3b8,color:#f8fafc
    classDef pii fill:#450a0a,stroke:#f87171,color:#fef2f2
    classDef wall fill:#991b1b,stroke:#ef4444,stroke-width:3px,color:#ffffff
    classDef clean fill:#052e16,stroke:#4ade80,color:#f0fdf4
    classDef infra fill:#1e293b,stroke:#38bdf8,color:#f8fafc
    classDef ctrl fill:#1e1b4b,stroke:#818cf8,color:#eef2ff
    classDef serve fill:#3b0764,stroke:#c084fc,color:#faf5ff

    subgraph PRODUCERS["Producers (Source Ingest & Transaction Stream)"]
        direction LR
        MUN["Municipal Open Data APIs<br/>(CKAN / ArcGIS)"]:::prod
        STAT["StatCan Static Archives<br/>(ODB + ODA)"]:::prod
        PROD["producer/ Synthetic Generator<br/>& chaos.py (Isolated CI)"]:::prod
        BF["producer/ --mode backfill<br/>(raw Zstd Parquet)"]:::prod
        RP["Redpanda Broker<br/>(--memory 512M)"]:::infra
        PROD --> RP
    end

    subgraph INGEST["Ingestion Layer"]
        direction LR
        DLT["Python 3.14 / dlt Adapters<br/>(Apache 2.0 OSS; naming=direct; ETag/REST)"]:::ctrl
        GATE["Pydantic Contract Gateway<br/>(x-pii: true -> pii: true; semantic checks)"]:::ctrl
    end

    MUN & STAT --> DLT
    RP -- "stream JSON" --> GATE
    BF -- "backfill Parquet" --> GATE

    subgraph GARAGE["Garage S3 v2.6.0 (s3.local — SeaweedFS-Portable)"]
        direction TB

        subgraph LANDING["Bucket 1: landing/ (No Iceberg)"]
            RAW_FILES["Bulk Static Archives<br/>(StatCan ODB/ODA, Toronto CSV)<br/>ETag / Last-Modified cache; 30-day TTL"]:::pii
        end

        subgraph WAREHOUSE["Bucket 2: warehouse/ (Strictly Iceberg via Lakekeeper — Zero S3 TTL)"]
            direction TB
            subgraph PRE_WALL["Pre-Wall Zone (Contains Real & Synthetic PII)"]
                direction LR
                ING_SRC["ingest_source.*<br/>(Per-City Raw Permits + statcan_odb_raw / statcan_oda_raw)<br/>dlt naming=direct; schema evolution"]:::pii
                ING_TX["ingest_transactions.property_transactions<br/>(Pydantic-validated typed Iceberg; pii: true tags)"]:::pii
                DLQ["ingest_transactions.dlq_property_transactions<br/>(Error-Envelope Quarantine)"]:::pii
            end

            PII_WALL{{"HARD PII REDACTION WALL<br/>SQLMesh Scrubbing + Soda Core Fail-Fast Leak Assertions"}}:::wall

            subgraph POST_WALL["Post-Wall Zone (Zero PII — De-Identified Analytical Core)"]
                direction LR
                CORE["core_spatial.* (Materialized)<br/>dim_buildings, fct_permit_lifecycle,<br/>dim_ownership_history (SCD2)"]:::clean
                MART["mart_analytics.* (Virtual Views + Rollups)<br/>Area/Ward Metrics, H3 Hexes,<br/>dim_data_sources (Phase 3 materialized; OGL Credit)"]:::clean
                FINOPS["system_finops<br/>(Compute, Scan & Token Cost)"]:::infra
            end

            ING_SRC & ING_TX --> PII_WALL
            PII_WALL --> CORE
            CORE --> MART
        end

        subgraph SERVING_B["Bucket 3: serving/ (No Iceberg)"]
            direction LR
            LANCE["LanceDB Vector Tables<br/>(Scrubbed Text + Metadata Filters)"]:::serve
            TILES["Map Artifacts (Stretch)<br/>(.pmtiles / GeoParquet Time-Slider)"]:::serve
        end
    end

    DLT -- "bulk archives (ETag cache)" --> RAW_FILES
    RAW_FILES -- "dlt load" --> ING_SRC
    DLT -- "REST pages (direct)" --> ING_SRC
    GATE -- "Pass" --> ING_TX
    GATE -- "Fail" --> DLQ

    subgraph COMPUTE_SPINE["Compute, Orchestration & Governance Spine"]
        direction LR
        SQLM["DuckDB (spatial + h3) + SQLMesh<br/>(AST Virtual Envs in GitHub Actions)"]:::ctrl
        DAG["Dagster (dagster dev)<br/>Assets, Soda Checks & Compaction"]:::ctrl
        MARQ["OpenLineage -> Marquez<br/>(Column Lineage, _data_origin, pii: true tags)"]:::ctrl
        ERASE["Tag-Driven Erasure Asset<br/>(pii: true; Iceberg Positional Deletes)"]:::ctrl
        PG[("Shared Postgres 18.7<br/>catalog_db | dagster_db | marquez_db")]:::infra
        LAKE["Lakekeeper v0.15.2<br/>(Rust Iceberg REST; local allowall)"]:::infra
    end

    SQLM <--> LAKE
    LAKE <--> WAREHOUSE
    LAKE & DAG & MARQ --> PG
    DAG -. "Orchestrates" .-> DLT & GATE & SQLM
    SQLM & DAG -. "OpenLineage Events" .-> MARQ
    MARQ -. "Telemetry" .-> FINOPS
    MARQ -- "Query pii: true Tables" --> ERASE
    ERASE -- "Positional Delete (owner_id)" --> ING_TX

    subgraph CONSUMERS["AI & Serving Consumers (Zero PII Blast Radius)"]
        direction LR
        RAG["RAG Pipeline & Eval Gate<br/>(PII Scrub -> bge-small -> Ragas/Promptfoo<br/>via OpenRouter ZDR)"]:::serve
        BSL["Boring Semantic Layer (YAML / Ibis)<br/>MCP-Ready & Cube-Portable"]:::serve
        MAP["North Star Time-Slider Map<br/>(MapLibre GL JS / Deck.gl)"]:::serve
        LLM["Safe LLM Area & Timeline Queries<br/>+ BI Charts"]:::serve
    end

    CORE --> RAG
    RAG -- "Promote Alias on Eval Pass" --> LANCE
    MART --> BSL --> LLM
    LANCE --> LLM
    MART & CORE --> TILES --> MAP
    MART --> MAP
```

Source ingest splits by transport: bulk static archives (StatCan ODB/ODA, Toronto
CSV) cache in `landing/` with `ETag`/`Last-Modified` and then load through
`dlt`; Brampton and Kitchener ArcGIS REST pages write directly to
`ingest_source.*`. Both paths use `dlt` `naming="direct"` and preserve raw
column names. ODB geometry is stored as WKT in
`ingest_source.statcan_odb_raw.geom_wkt`. Both transaction stream inputs — the Redpanda
stream and the backfill Parquet — pass through the same contract gateway.

**Stable identifiers.** The Kafka topic and consumer group, Iceberg namespaces
and tables, envelope columns, buckets, scoped roles, catalog name, contract
version, and dlt destination/pipeline/state names become migrations once real
data is written. The frozen values and the change rule live in
[`roadmap.md` §3 Stable external identifiers](roadmap.md#stable-external-identifiers).

## Spatial & Temporal Entity Sketch

```mermaid
flowchart TB
    classDef raw fill:#450a0a,stroke:#f87171,color:#fef2f2
    classDef hop fill:#1e1b4b,stroke:#818cf8,color:#eef2ff
    classDef core fill:#052e16,stroke:#4ade80,color:#f0fdf4
    classDef out fill:#3b0764,stroke:#c084fc,color:#faf5ff

    subgraph RAW_ENT["1. Ingestion Entities (Pre-PII Wall)"]
        direction LR
        P_RAW["<b>ingest_source.&lt;city&gt;_permits_raw</b><br/>raw source-cased columns preserved<br/>(e.g., PERMIT_NUM, REVISION_NUM)<br/>STREET_* / BUILDER_NAME [PII]<br/>APPLICATION_DATE, ISSUED_DATE, COMPLETED_DATE<br/>STATUS, WORK, EST_CONST_COST, DESCRIPTION<br/>native_geom (optional)<br/>_city, _source_id, _batch_id, _data_origin<br/>(canonical aliases in Phase 3)"]:::raw

        ODA["<b>ingest_source.statcan_oda_raw</b><br/>raw columns: street_no, str_name, str_type, str_dir<br/>latitude, longitude, csduid<br/>(Phase 3 derives norm_street_key)"]:::raw

        ODB["<b>ingest_source.statcan_odb_raw</b><br/>raw PK: id; csduid filter key<br/>geom_wkt VARCHAR (WKT MULTIPOLYGON Z, EPSG:3347)<br/>upstream source_id preserved; odb_id is Phase 3 alias<br/>(Empty '..' metadata cols retained)"]:::raw

        TX_RAW["<b>ingest_transactions.property_transactions</b><br/>PK: transaction_id | FK: odb_id<br/>status (LISTED->CONDITIONAL->CLOSED->REGISTERED)<br/>sale_price_cad, event_ts<br/>owner_id [PII], grantors[].name [PII], grantees[].name/email [PII]<br/>encumbrances[]<br/>deed_covenants_or_notes, _source_id, _data_origin, _batch_id"]:::raw
    end

    subgraph HOPS["2. Spatial Resolution, Reprojection & Scrubbing (SQLMesh + DuckDB)"]
        direction LR
        GEO["<b>ODA-First Geocoding & Reprojection</b><br/>Primary: norm(street) + csduid -> ODA (EPSG:4326)<br/>Shortcut: native_geom passthrough if provided<br/>ST_Transform(pt, 'EPSG:3347')"]:::hop

        SJOIN["<b>Point-to-Polygon Spatial Join (EPSG:3347)</b><br/>ST_GeomFromText(geom_wkt) + ST_Force2D<br/>1. ST_Contains(odb.geom, pt)<br/>2. Fallback: ST_DWithin(odb.geom, pt, 15m)<br/>3. Unmatched -> _match_method = 'unmatched_greenfield'"]:::hop

        SCRUB["<b>PII Redaction & Surrogate Keying</b><br/>Drop street_components, builder_name, owner_id, grantors[].name, grantees PII<br/>Derive owner_entity_sk + owner_type (indiv | corp)<br/>Regex/NER scrub free-text descriptions"]:::hop
    end

    P_RAW -- "norm(street) + csduid" --> GEO
    ODA -- "lon/lat lookup" --> GEO
    GEO -- "pt (EPSG:3347)" --> SJOIN
    ODB -- "geom_wkt (WKT, EPSG:3347)" --> SJOIN
    SJOIN --> SCRUB
    TX_RAW -- "FK: odb_id" --> SCRUB

    subgraph CORE_ENT["3. De-Identified Core Entities (Materialized in Iceberg)"]
        direction LR
        DIM_B["<b>core_spatial.dim_buildings</b><br/>PK: odb_id | csduid<br/>geom POLYGON (EPSG:3347)<br/>footprint_m2 = ST_Area(geom)<br/>perimeter_m = ST_Perimeter(geom)<br/>h3_index (res 8 & 9)"]:::core

        FCT_P["<b>core_spatial.fct_permit_lifecycle</b><br/>PK: permit_sk | FK: odb_id (nullable)<br/>_match_method, _data_origin, _source_id<br/>valid_from, valid_to (Temporal Interval)<br/>application_date -> completed_date<br/>status, work_type, cost_bracket<br/>scrubbed_description (Zero PII)"]:::core

        DIM_O["<b>core_spatial.dim_ownership_history (SCD2)</b><br/>PK: ownership_sk | FK: odb_id<br/>owner_entity_sk, owner_type<br/>valid_from, valid_to (Temporal Interval)<br/>sale_price_cad, scrubbed_deed_notes"]:::core
    end

    ODB -- "Derived Geometry" --> DIM_B
    SCRUB --> FCT_P
    SCRUB --> DIM_O
    DIM_B -. "1 : N (odb_id)" .-> FCT_P
    DIM_B -. "1 : N (odb_id)" .-> DIM_O

    subgraph SERVING_ENT["4. Consumption & Time-Slider Surfaces"]
        direction LR
        MARTS["<b>mart_analytics (Virtual Views + H3 Rollups)</b><br/>Municipal/Ward/CSD Timelines<br/>Redevelopment Penetration & Flip Velocity<br/>Capital Improvement Ratio & OGL Credit<br/>dim_data_sources (Phase 3 materialized)"]:::out

        MAP_RAG["<b>Time-Slider Map & Hybrid RAG</b><br/>Map: GPU filter (start_ts <= t <= end_ts)<br/>RAG: LanceDB hybrid filter on odb_id, status,<br/>cost_bracket, footprint_m2_bucket, valid_from/to"]:::out
    end

    DIM_B & FCT_P & DIM_O --> MARTS
    DIM_B & FCT_P & DIM_O --> MAP_RAG
```

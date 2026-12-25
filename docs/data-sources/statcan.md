---
doc_authority: fact
---

# Statistics Canada Reference Sources (ODB v3 & ODA v1 — Ontario)

Host-side discovery profile for Statistics Canada's Open Database of Buildings
(ODB) and Open Database of Addresses (ODA), used as the national spatial and
geocoding anchor for Phase 2 ingestion, Phase 3 spatial resolution, and Phase 0
offline fixtures.

> **Privacy note:** This profile contains only schema metadata, aggregate
> counts, and licence terms. It contains no raw address records, no sample ODB
> `id` values, and no downloaded datasets.

## Probe Environment

- Host-only, manual discovery run. Not run in CI or the agent sandbox.
- DuckDB v2.0.1 with the `spatial` and `encodings` extensions.
- ODB v3 and ODA v1 archives downloaded manually on the host and kept outside
  the repository.
- The numbers below are aggregate results from those host probes and the
  bundled metadata PDFs.

## Source Inventory

| Dataset | Catalogue / Version | Release Date | Collection Window | Update Cadence | Format | Compressed Size | Uncompressed Size | Ontario Row Count |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Open Database of Buildings (ODB)** | `34-26-0001` (Issue `2018001`, v3.0) | 2025-04-15 | Nov 2024 – Apr 2025 | Irregular / periodic LODE releases | Zipped GeoPackage (`.gpkg`, 3 Ontario shards) | 1,043 MB total (`375` + `369` + `299` MB) | 2,523 MB total (`890` + `920` + `713` MB) | 5,695,485 |
| **Open Database of Addresses (ODA)** | `46-26-0001` (Issue `2021001`, v1.0) | 2021-04-29 | Jan – Apr 2021 | Irregular; frozen at v1.0 since 2021-04-29 pending full integration in a National Address Register (NAR) | Zipped CSV (`.csv`) plus `Data_Sources.csv` sidecar | 162 MB | 659 MB | 4,033,020 |

`ODA_v1_metadata.pdf` §1 describes ODA as intended for use “until full
integration in a National Address Register.” NAR is the cleaner source if
Phase 3 later needs fresher addresses or postal codes; it is out of scope for
Phase 0, and ODA v1.0 remains the fixture and geocoding anchor for this ticket.

The versions, download URLs, CRS, and licence metadata above are codified in
`ingestion/config/federal_sources.yaml` and validated against
`contracts/federal_sources.schema.json`.

The source ingest adapters under `src/canadian_buildings/ingest/statcan/` consume
those entries directly: the ODB adapter reads all three Ontario shards, the ODA
adapter reads the single Ontario zip, both keep attribute values verbatim and
filter rows to the enabled city `csduid`s, and ODB geometry is stored as
`MULTIPOLYGON Z` WKT in `geom_wkt` (decoded with `shapely`, without the GDAL
stack).

### Verified Download URLs (Ontario)

- **ODB v3 landing page:** `https://www150.statcan.gc.ca/n1/pub/34-26-0001/342600012018001-eng.htm`
  - Shard 1 (`2,000,000` rows, `375 MB` zip / `890 MB` `.gpkg`): `https://www150.statcan.gc.ca/pub/34-26-0001/2018001/zip/ODB_v3_ON_1.zip`
  - Shard 2 (`2,000,000` rows, `369 MB` zip / `920 MB` `.gpkg`): `https://www150.statcan.gc.ca/pub/34-26-0001/2018001/zip/ODB_v3_ON_2.zip`
  - Shard 3 (`1,695,485` rows, `299 MB` zip / `713 MB` `.gpkg`): `https://www150.statcan.gc.ca/pub/34-26-0001/2018001/zip/ODB_v3_ON_3.zip`
- **ODA v1 landing page:** `https://www.statcan.gc.ca/en/lode/databases/oda`
  - Ontario (`4,033,020` rows, `162 MB` zip / `659 MB` `.csv`): `https://www150.statcan.gc.ca/n1/en/pub/46-26-0001/2021001/ODA_ON_v1.zip`

## ODB v3 Schema & Spatial Profile

- **CRS:** `EPSG:3347` — NAD83 / Statistics Canada Lambert Conformal Conic
  (GRS 1980 ellipsoid, linear unit: metre).
- **Geometry type:** `3D Multi Polygon` (`MultiPolygon Z`). Zero `NULL` or
  empty geometries across all `5,695,485` Ontario rows. Use `ST_Force2D(geom)`
  before any 2D-only export (for example, `.pmtiles`).
- **Primary key:** `id` (`5,695,485` distinct values across all 3 shards; 100%
  32-character lowercase hex strings generated internally by StatCan). Alias
  `id AS odb_id` in Phase 3 Core.
- **CSD boundaries:** Conflated to Statistics Canada **2021** Census Subdivision
  boundaries (`csduid`, `csdname`).
- **Spatial deduplication:** Per `ODB_v3_metadata.pdf`, StatCan removes
  overlapping polygons during compilation (retaining the richest record) and
  drops source point features after 5 m attribute enrichment.
- **Sidecar encoding:** `ODB_v3_data_providers.csv` is `UTF-8`.

### Observed GeoPackage Schema (`ODB_v3_ON_*.gpkg`)

> **PDF vs. file note:** `ODB_v3_metadata.pdf` lists `csduid`, `year_built`,
> `units`, `floors`, `sq_ft`, and `height` as numeric types, but the shipped
> GeoPackages store all non-`fid` attribute columns as `VARCHAR` because of
> StatCan `..` missing-value placeholders.

| Column | Observed Type | Role in Stack | Missing / `..` Rate (ON) |
| --- | --- | --- | --- |
| `fid` | `BIGINT` | GeoPackage internal row ID (ignored) | 0.00% |
| `id` | `VARCHAR` | Persistent physical entity key (`odb_id`, 32-character lowercase hex) | 0.00% |
| `source_id` | `VARCHAR` | Upstream municipal feature ID (raw metadata) | — |
| `source` | `VARCHAR` | Upstream provider name | — |
| `dataset` | `VARCHAR` | Upstream dataset(s), semicolon-delimited | — |
| `csduid` | `VARCHAR` | 2021 Census Subdivision key (filter/partition key) | — |
| `csdname` | `VARCHAR` | 2021 Census Subdivision name | — |
| `prov_terr` | `VARCHAR` | Two-letter province/territory code (`ON`) | — |
| `name` | `VARCHAR` | Descriptive (ignored in Core) | 99.63% |
| `type` | `VARCHAR` | Descriptive (ignored in Core) | 86.21% |
| `address` | `VARCHAR` | Descriptive (ignored in Core) | 53.76% |
| `year_built` | `VARCHAR` | Descriptive (ignored in Core) | 98.64% |
| `units` | `VARCHAR` | Descriptive (ignored in Core) | 99.06% |
| `floors` | `VARCHAR` | Descriptive (ignored in Core) | 94.14% |
| `sq_ft` | `VARCHAR` | Descriptive (ignored in Core) | 97.61% |
| `height` | `VARCHAR` | Descriptive (ignored in Core) | 87.64% |
| `geom` | `GEOMETRY('EPSG:3347')` | `3D Multi Polygon` footprint (`ST_Area`, `ST_Perimeter`, spatial join) | 0.00% |

## ODA v1 Schema & Geocoding Profile

- **CRS:** `EPSG:4326` — WGS84 standard ellipsoid, decimal degrees truncated to
  5 decimal places (approximately 1.1 m precision at Ontario latitudes).
- **Coordinate completeness:** `0` null or unparseable coordinates and `0`
  coordinates outside the Ontario bounding box
  (`lon ∈ [-95.2, -74.3]`, `lat ∈ [41.6, 56.9]`) across all `4,033,020` rows.
- **Keys:** `id` (`4,033,020` distinct rows) and `group_id` (`3,198,623`
  distinct groups). Per `ODA_v1_metadata.pdf`, `id` is a Blake2b hash of
  coordinates plus processed address components, and `group_id` groups rows
  sharing `csduid`, `street_no`, and processed address components across
  multiple points or units.
- **CSD boundaries:** Spatially joined to Statistics Canada **2016** Census
  Subdivision boundaries. `csduid` values match ODB v3's 2021 boundaries for
  all candidate Ontario cities below, but the boundary vintages differ. Use
  ODB's `csduid` as canonical and do not assume identical boundary geometry.
- **CSV parsing and encoding quirks:**
  - `ODA_ON_v1.csv` scans cleanly as `UTF-8`, but requires explicit
    `quote='"'` and `escape='"'`. Auto-sniffers sampling early rows detect no
    quotes and fail at row `80,534` on a quoted street name containing an
    embedded comma.
  - Sidecar `Data_Sources.csv` is **Windows-1252 (`CP1252`)**, not `UTF-8`.
  - `ODA_v1_metadata.pdf` refers to `source_id` as `id source` and `group_id`
    as `id_group`; the CSV headers are `source_id` and `group_id`.

### Observed CSV Columns (`ODA_ON_v1.csv`)

Ingest with `all_varchar=true` (casting `latitude`/`longitude` to `DOUBLE`
downstream) because `street_no` contains `63,079` non-numeric values plus
`22,553` missing values, and `csduid` should stay `VARCHAR` to match ODB v3.

| Column Group | Columns | Notes |
| --- | --- | --- |
| Coordinates | `latitude`, `longitude` | `DOUBLE` (`EPSG:4326`), 5 decimal places, 100% populated |
| Identifiers | `source_id`, `id`, `group_id` | `id` unique per row; `group_id` collapses multi-unit or multi-point addresses |
| Raw Address | `street_no`, `street`, `str_name`, `str_type`, `str_dir`, `unit`, `city`, `postal_code`, `full_addr` | `postal_code` is `96.15%` missing (`3,877,835` rows); `unit` is present on `483,888` rows |
| Processed Address (RASK) | `city_pcs`, `str_name_pcs`, `str_type_pcs`, `str_dir_pcs` | Standardized by modified StatCan RASK; see normalization caveats below |
| Geography & Provenance | `csduid`, `csdname`, `pruid`, `provider` | `csduid` from 2016 CSD boundaries; multiple `provider`s can overlap inside one `csduid` |

## Candidate Ontario CSD Coverage

| `csduid` | Municipality | ODB Footprints | ODB Shards Spanned | Avg Footprint (m²) | ODA Address Rows | ODA Unique `group_id`s | ODA Provider(s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| `3520005` | Toronto | 567,869 | 2 | 233.6 | 527,026 | 523,089 | `Toronto` (`1.01` rows/group) |
| `3521005` | Mississauga | 228,017 | 1 | 228.8 | 235,653 | 147,580 | `Regional Municipality of Peel` (`1.60` rows/group) |
| `3521010` | Brampton | 215,819 | 1 | 183.5 | 340,187 | 267,512* | `City of Brampton` (`217,800`) + `Regional Municipality of Peel` (`122,387`) |
| `3530013` | Kitchener | 122,837 | 1 | 136.9 | 188,268 | 131,330* | `Region of Waterloo` (`107,743`) + `The Corporation of the City of Kitchener` (`80,525`) |
| `3506008` | Ottawa | 391,312 | 1 | 152.8 | 383,870 | 323,275 | `City of Ottawa` (`1.19` rows/group) |
| `3525005` | Hamilton | 223,106 | 1 | 201.1 | 256,041 | 168,325 | `City of Hamilton` (`1.52` rows/group) |

\*Sum of per-provider distinct `group_id` counts; cross-provider overlap exists
within the same `csduid`.

## Join, Ingestion & Normalization Notes (Phases 2 & 3)

1. **Always union all Ontario ODB shards before `csduid` filtering:** StatCan
   caps shards at `2,000,000` rows, and Toronto (`3520005`) spans 2 shards.
   Phase 2 must iterate all shards for a province before filtering by
   configured `csduid`s.
2. **Never join ODA on `postal_code`:** `96.15%` of Ontario ODA rows lack a
   postal code. Join on
   `(csduid, street_no_norm, str_name_norm, str_type_norm, str_dir_norm)`.
3. **Collapse ODA by `group_id` and deduplicate overlapping providers:**
   Multi-unit parcels (for example, Mississauga at `1.60` rows per `group_id`)
   and overlapping regional plus local providers (Brampton, Kitchener) will
   fan out permit joins unless ODA is aggregated to one representative
   `(lon, lat)` per `(csduid, group_id)` or normalized address key before
   joining.
4. **Normalize street types beyond `str_type_pcs`:** Despite RASK processing,
   `str_type_pcs` mixes abbreviated and expanded tokens (`DR` vs. `DRIVE`,
   `CRES` vs. `CRESCENT`, `CRT` vs. `COURT`, `AVE` vs. `AV`) and is `NULL` on
   `166,736` rows (rural numbered roads or sidelines without a suffix, plus
   occasional compound street names where a type-like word stays embedded in
   `str_name_pcs`). Phase 3 should apply a canonical abbreviation map on both
   permits and ODA, plus a reconstructed full-street fallback
   (`CONCAT_WS(' ', name, type, dir)`).
5. **Reprojection and geometry preparation:** Reproject ODA and permit points
   from `EPSG:4326` to `EPSG:3347` via `ST_Transform`, match via
   `ST_Contains(odb.geom, pt)` with a `15 m` `ST_DWithin` proximity fallback,
   and note that ODB v3 supplements municipal outlines with `40,328`
   `Government of Canada` (`Automatically Extracted Buildings`) footprints
   across the four GTA/Waterloo candidate CSDs.

## Fixture Implications (Phase 0)

- Copy the column names and observed types from the schemas above, but populate
  every fixture with 100% synthetic values.
- Never sample raw ODA address rows or ODB records into fixtures, tests, or
  documentation.
- The committed Phase 0 fixtures live in
  `tests/fixtures/statcan/statcan_odb_v3_on.geojson` and
  `tests/fixtures/statcan/statcan_oda_v1_on.csv`.
- Synthetic ODA points use `EPSG:4326` longitude/latitude. Real ODB v3 is an
  `EPSG:3347` `MultiPolygon Z` GeoPackage; the Phase 0 ODB fixture is a 2D
  WGS84 GeoJSON simplification so it stays plain text and diffable without a
  GIS tool.

## Licence & Attribution

Both ODB v3 and ODA v1 are published by Statistics Canada under the **Open
Government Licence – Canada**. The consolidated, config-synced attributions for
all sources live in [`docs/attribution.md`](../attribution.md).

- **License ID:** `ogl-canada`
- **Licence Name:** `Open Government Licence – Canada`
- **Licence URL:** `https://open.canada.ca/en/open-government-licence-canada`
- **Required Attribution Text:** `Contains information licensed under the Open Government Licence – Canada.`
- **Suggested Citations:**
  - `Statistics Canada. (2025). Open Database of Buildings (Version 3.0). https://www150.statcan.gc.ca/n1/pub/34-26-0001/342600012018001-eng.htm`
  - `Statistics Canada. (2021). Open Database of Addresses (Version 1.0). https://www.statcan.gc.ca/en/lode/databases/oda`

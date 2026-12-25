---
doc_authority: fact
---

# Municipal Building-Permit Sources (Ontario — Toronto, Brampton, Kitchener)

Host-side discovery profile for municipal building-permit feeds, used as the
Phase 2 ingestion targets and Phase 3 spatial-resolution inputs. This profile is
the municipal companion to [`statcan.md`](statcan.md), which defines the ODB/ODA
anchor. It covers three selected Ontario municipalities — spanning CKAN and
ArcGIS REST plus ODA-first and native-geometry paths — and one rejected
candidate.

> **Privacy note:** This profile contains schema metadata, aggregate counts,
> licence terms, and synthetic record shapes only. It contains no raw permit
> records, no real addresses, builder/contractor/applicant/staff names,
> permit/parcel/roll identifiers, or coordinates, and no host filesystem paths.
> Raw probes were kept in an ephemeral host directory outside the repository and
> are not committed.

## Probe Environment

- Host-only, manual discovery run. Not run in CI or the agent sandbox.
- DuckDB v2.0.1 with the `spatial` extension.
- StatCan ODB v3 and ODA v1 profiles from [`statcan.md`](statcan.md); Ontario
  ODB/ODA files were reused rather than downloading new provincial extracts.
- Temporary probe files and downloaded CSV/GeoJSON samples were kept outside the
  repository. No raw municipal data files are tracked or committed.
- Observation date for live counts and headers: **2026-12-04**.
- Counts below are observed snapshots, not contractual guarantees. Where the
  static CSV and CKAN datastore disagree, both values are recorded.

## Reading This Profile

Source field names below are city-native, not normalized. The same concept can
have different names and types in each feed; Phase 2/3 maps them to canonical
columns.

### Key Identifiers

| Identifier | Meaning | Caveat |
| --- | --- | --- |
| `csduid` | 7-digit Statistics Canada Census Subdivision ID | `35` = Ontario; ODB uses 2021 boundaries, ODA uses 2016; store as `VARCHAR` |
| `OBJECTID` | ArcGIS feature/row ID | Not a permit ID; sparse in Brampton; Kitchener reassigns contiguous 1..N IDs on layer rebuilds |
| `FOLDERRSN` | Municipal folder/record serial number | Opaque internal key; not comparable across cities |
| `PERMIT_NUM` / `PERMITNUMBER` / `PERMITNO` | City-local permit number | Formats differ; not globally unique |
| `REVISION_NUM` | Toronto permit revision suffix | Paired with `PERMIT_NUM` (1,279 pairs still overlap across Active and Cleared) |
| `_id` | CKAN datastore row ID | Not a permit ID |
| `GEO_ID` | Toronto internal geographic/address ID | Intentionally bypassed for cross-city portability |
| `GIS_ID` | Brampton internal GIS ID | Not a permit ID |
| `PARCELID` | Kitchener parcel ID | Not the ODB `id` |
| `ROLL_NO` | Ontario assessment roll number | Location-linked / PII-bearing |
| `odb_id` / `group_id` | StatCan ODB primary key / ODA grouping key | See [`statcan.md`](statcan.md) |

`csduid` examples:

| City | `csduid` | Province | Census division | Subdivision |
| --- | --- | --- | --- | --- |
| Toronto | `3520005` | `35` Ontario | `20` Toronto | `005` |
| Brampton | `3521010` | `35` Ontario | `21` Peel | `010` |
| Kitchener | `3530013` | `35` Ontario | `30` Waterloo | `013` |
| Mississauga | `3521005` | `35` Ontario | `21` Peel | `005` |

### Source-Native Column Names

| Concept | Toronto | Brampton | Kitchener |
| --- | --- | --- | --- |
| Permit number | `PERMIT_NUM` + `REVISION_NUM` | `PERMITNUMBER` | `PERMITNO` |
| Address | `STREET_NUM`, `STREET_NAME`, `STREET_TYPE`, `STREET_DIRECTION` | `ADDRESS` | `FOLDERNAME` |
| Permit type | `PERMIT_TYPE` | `SUBDESC`, `WORKDESC` | `PERMIT_TYPE`, `PERMIT_TYPE_CODE` |
| Status | `STATUS` | `STATUSDESC` | `PERMIT_STATUS`, `STATUS_CODE` |
| Native geometry | — (ODA-first) | `SHAPE` | Feature geometry |
| Location / parcel key | `GEO_ID`, `WARD_GRID` | `GIS_ID`, `FOLDERRSN` | `PARCELID`, `ROLL_NO`, `FOLDERRSN` |
| Dates | `APPLICATION_DATE`, `ISSUED_DATE`, `COMPLETED_DATE` | `ISSUEDATE`, `INDATE`, `PROCESSDATE`, `EXPIRYDATE` | `APPLICATION_DATE`, `ISSUE_DATE`, `FINAL_DATE`, `EXPIRY_DATE` |

## Starter Set & Decision Log

All three selected cities are in Ontario so the local StatCan ODB v3 / ODA v1
profiles can be reused. The set deliberately covers both platform families and
both geometry paths.

| City | `csduid` (StatCan CSD ID) | Platform | Geometry Path | Licence | Decision |
| --- | --- | --- | --- | --- | --- |
| **Toronto** | `3520005` | CKAN (`open.toronto.ca`) | ODA-first (intentionally bypasses Toronto `GEO_ID`; single ODA provider at `1.01` rows/group) | Open Government Licence – Toronto | **Selected (spatial pilot)** |
| **Brampton** | `3521010` | ArcGIS Server 11.5 `MapServer/0` (exposed as `type: "Feature Layer"`) | Native `esriGeometryPoint` (bypasses Brampton's 2-provider ODA overlap) | Creative Commons Attribution 4.0 International (CC BY 4.0) | **Selected** |
| **Kitchener** | `3530013` | ArcGIS Online `FeatureServer/0` | Native `esriGeometryPoint` (bypasses Kitchener's 2-provider ODA overlap) | Open Government Licence – City of Kitchener v1.0 | **Selected** |
| **Mississauga** | `3521005` | ArcGIS Hub | Native geometry (`35,742` CSV rows observed) | Custom City of Mississauga Terms of Use | **Rejected (licence)** |

### Rejection & Deferral Notes

- **Mississauga (rejected):** The custom Terms of Use are revocable at will
  without notice, require downstream recipients of original or modified datasets
  to agree to and be bound by Mississauga's Terms of Use (incompatible with CC
  BY 4.0's "no additional restrictions" clause in combined derived products),
  impose a mandatory prompt error-notification obligation, include broad user
  indemnification, and let the City require credit removal.
- **Socrata (deferred):** Socrata was optional under this ticket and deferred to
  keep Phase 0 within the Ontario ODB/ODA baseline.
- **Ottawa and Hamilton (not surveyed):** Ottawa publishes Excel spreadsheets and
  Hamilton freshness was unchecked. Both remain candidates for a later
  expansion rather than Phase 0 blockers. Additional candidate cities can be
  selected based on the ODB data providers.

## Platform Profiles

### CKAN (Toronto)

- **Base API:** `https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action`
- Each feed pins its static CSV with an explicit CKAN `resource_id` in
  `ingestion/config/cities.yaml`. `package_show` resolves that resource's URL
  and metadata; it is not used to choose among resources. Selection never uses
  resource names, descriptions, URL text, or `last_modified` / `created`
  timestamps. A missing, duplicated, or non-CSV configured resource fails the
  source closed.
- **Preferred ingest path:** the pinned static CSV resolved from
  `package_show`, downloaded with conditional `ETag` / `Last-Modified` headers.
  This avoids hundreds of paged `datastore_search` calls and preserves
  `Content-Length`, `ETag`, and `Last-Modified` that `/datastore/dump/` strips.
- **`datastore_search`:** supports `limit=0` counts, `sort=_id asc`, `offset`,
  and clean empty-tail termination (`records: []` past `total`). Useful as a
  secondary discovery/count path.
- **`datastore_search_sql`:** blocked by Toronto's WAF for external callers.
- **`/datastore/dump/`:** streams `HTTP/2 200` as
  `application/octet-stream` without `Content-Length`, `ETag`, or
  `Last-Modified`.
- **Auth and headers:** no auth or cookies required; served behind AWS
  CloudFront (`via: ...cloudfront.net`, `x-amz-cf-pop: YTO53-P2`,
  `alt-svc: h3`). Five sequential `datastore_search` probes (0.5 s spacing)
  returned `HTTP/2 200` in `0.15–0.24 s` with no `X-RateLimit-*`,
  `Retry-After`, or `Set-Cookie` headers.
- **Cache headers:** `datastore_search` returns
  `cache-control: public, max-age=900, must-revalidate` and `vary: Cookie`,
  with no `ETag` or `Last-Modified`; static CSV returns
  `cache-control: no-cache, public, max-age=900, must-revalidate` plus both
  validators.
- **Alternate formats:** static XML (`236 MB` Active / `590 MB` Cleared) and
  static JSON (`174 MB` Active / `434 MB` Cleared) are 2.7×–3.8× larger than
  CSV with no schema advantage. Use CSV.

### ArcGIS REST (Brampton & Kitchener)

Brampton's ArcGIS Server `MapServer/0` and Kitchener's ArcGIS Online
`FeatureServer/0` expose the same `/query` REST interface and work with one
ArcGIS REST GeoJSON adapter. The platform labels differ:

| City | Service | ArcGIS Product | `type` | `capabilities` |
| --- | --- | --- | --- | --- |
| Brampton | `MapServer/0` | ArcGIS Server 11.5 / CIM 3.5.0 on IIS 10 / ASP.NET | `Feature Layer` | `Query,Map,Data` |
| Kitchener | `FeatureServer/0` | ArcGIS Online | Feature layer | `Query,Extract` |

Shared behavior:

- Request `f=geojson` and `outSR=4326`; both services advertise
  `supportedQueryFormats: "JSON, geoJSON, PBF"`.
- Use **keyset pagination** (`where=OBJECTID > <last_oid>&orderByFields=OBJECTID ASC&resultRecordCount=<max>&outSR=4326&f=geojson`)
  rather than `resultOffset` to avoid offset drift and O(n) scans on live,
  sparse object IDs.
- `exceededTransferLimit` is `true` on non-final pages and `null` on the final
  page for both services.
- Date fields return epoch milliseconds in JSON/GeoJSON; honor each service's
  `dateFieldsTimeReference`.
- No auth or cookies required. Both return `ETag`; neither advertises standard
  `X-RateLimit-*` headers.
- **Prefer REST GeoJSON over Hub CSV exports.** Hub CSVs required
  `strict_mode=false`, `null_padding=true`, and `parallel=false` because of
  embedded quotes/newlines; Kitchener's Hub CSV also rewrote canonical field
  names to display aliases.
- **CRS policy:** request `outSR=4326` for a standard GeoJSON payload, then
  reproject deterministically from `EPSG:4326` to `EPSG:3347` in DuckDB Core
  with `always_xy := true`. Do not depend on per-city ESRI server datum
  transforms for the canonical spatial key.

## City Profiles

### Toronto — CKAN (`3520005`)

#### Endpoint & Resources

- **Base API:** `https://ckan0.cf.opendata.inter.prod-toronto.ca/api/3/action`
- **Packages:**

  - Active permits: `building-permits-active-permits` (package UUID
    `108c2bd1-6945-46f6-af92-02f5658ee7f7`)
  - Cleared permits: `building-permits-cleared-permits` (package UUID
    `9e42a85b-180f-4dc5-b0d7-d46661a6c0ec`)

| Resource | ID | Rows / Size | Validators | Role |
| --- | --- | --- | --- | --- |
| Active datastore | `6d0229af-bc54-46de-9c2b-26759b01dd05` | `185,810` rows | None on `/datastore/dump/` | Discovery/count path |
| Active static CSV | `dfce3b7b-4f17-4a9d-9155-5e390a5ffa97` | `185,992` rows; `63,425,250` bytes | `ETag`, `Last-Modified`, `Content-Length` | **Recommended** |
| Cleared-since-2017 datastore | `a96c0ba4-3026-402b-b09d-5b1268b8f810` | Not queried | None on `/datastore/dump/` | Discovery/count path |
| Cleared-since-2017 static CSV | `b41c3e9e-4d2d-4b09-a789-9569d8da407c` | `465,738` rows; `157,374,119` bytes | `ETag`, `Last-Modified`, `Content-Length` | **Recommended** |
| Historical cleared 2000–2016 static CSV | `c647bdae-0127-425e-86e6-2d88ff0e2adf` | `155,623,064` bytes; `last_modified: 2025-07-08T16:18:22.175020` | `last_modified` metadata | Optional backfill |

#### Resource Selection

`ingestion/config/cities.yaml` pins the static CSV resource for each feed:

| `feed_name` | `package_id` | `resource_id` | `enabled` | Role |
| --- | --- | --- | --- | --- |
| `active` | `building-permits-active-permits` | `dfce3b7b-4f17-4a9d-9155-5e390a5ffa97` | `true` | Default Active feed |
| `cleared` | `building-permits-cleared-permits` | `b41c3e9e-4d2d-4b09-a789-9569d8da407c` | `true` | Default Cleared feed |
| `historical` | `building-permits-cleared-permits` | `c647bdae-0127-425e-86e6-2d88ff0e2adf` | `false` | Opt-in 2000–2016 backfill |

`resource_id` is the sole selector. The optional `resource_name` is a
human-readable diagnostic label only; it never participates in selection.
The adapter skips disabled feeds before making any HTTP request, so the default
run resolves and downloads only Active and Cleared. Enabling `historical` adds
a third feed whose rows carry the archive `_source_url`; Phase 3 can use that
URL to deduplicate archive rows against Cleared. The archive is not downloaded
by the default run and is not committed by this repository.

Static CSV metadata observed on 2026-12-04:

- Active: `last_modified: 2026-12-04T10:23:35.693335`; HTTP
  `last-modified: Fri, 04 Dec 2026 10:23:36 GMT`; ETag
  `"1796379816.177-63425250-1303319080"`.
- Cleared: `last_modified: 2026-12-04T11:24:20.017835`; HTTP
  `last-modified: Fri, 04 Dec 2026 11:24:21 GMT`; ETag
  `"1796383461.179-157374119-1108808137"`.
- The Active static CSV snapshot (`185,992` rows) differs from the Active
  datastore `total` (`185,810` rows) by `182` rows.
- **Default union:** `651,730` rows (`185,992` Active + `465,738` Cleared), with
  `1,279` distinct `(PERMIT_NUM, REVISION_NUM)` pairs appearing in both feeds.
  Phase 3 Core must tag `_source_feed` and deduplicate deterministically. The
  historical 2000–2016 archive is excluded from this default union and is only
  ingested when `historical.enabled` is set to `true`.

#### Pagination, Auth & Change Detection

- No auth or cookies; CloudFront CDN; no standard rate-limit headers.
- Recommended change detection: `package_show` resource `last_modified` plus
  static CSV `ETag` / `Last-Modified`. `last_modified` is a change signal only;
  it is not used to select a resource.
- Fallback discovery: `datastore_search` with `limit=0`, `sort=_id asc`,
  `offset`, and empty-tail termination.
- `datastore_search_sql` is WAF-blocked; do not design around it.
- `/datastore/dump/` lacks the validators and `Content-Length`; prefer the
  static CSV resource URL from `package_show`.

#### Schema & Data-Quality Quirks

Active and Cleared share identical 32 columns.

| Group | Columns | Notes |
| --- | --- | --- |
| Identity | `_id`, `PERMIT_NUM`, `REVISION_NUM` | `(PERMIT_NUM, REVISION_NUM)` is not unique across Active + Cleared (`1,279` overlaps). |
| Classification | `PERMIT_TYPE`, `STRUCTURE_TYPE`, `WORK`, `STATUS` | Includes trade/sub-permits such as `Plumbing(PS)` alongside structural permits. |
| Address | `STREET_NUM`, `STREET_NAME`, `STREET_TYPE`, `STREET_DIRECTION`, `POSTAL`, `GEO_ID`, `WARD_GRID` | Address components are the ODA join key; `GEO_ID` is intentionally bypassed for cross-city portability. |
| Dates | `APPLICATION_DATE`, `ISSUED_DATE`, `COMPLETED_DATE` | ISO `YYYY-MM-DD` strings. |
| Description/use | `DESCRIPTION`, `CURRENT_USE`, `PROPOSED_USE` | Free text can carry incidental PII. |
| Units/cost | `DWELLING_UNITS_CREATED`, `DWELLING_UNITS_LOST`, `EST_CONST_COST` | `EST_CONST_COST` is a casting trap; see below. |
| Occupancy flags | `ASSEMBLY`, `INSTITUTIONAL`, `RESIDENTIAL`, `BUSINESS_AND_PERSONAL_SERVICES`, `MERCANTILE`, `INDUSTRIAL`, `INTERIOR_ALTERATIONS`, `DEMOLITION` | String flags; do not assume numeric. |
| PII | `BUILDER_NAME` | Direct business/individual name; mask downstream. |

- **`EST_CONST_COST`:** `81,050` Active rows (`43.6%`) contain the literal
  string `"DO NOT UPDATE OR DELETE THIS INFO FIELD"`, `2,865` rows are `NULL`,
  and numeric values include thousands separators (`"50,000"`, `"100,000"`).
  Clean sentinels and strip commas before numeric casting.
- **`POSTAL`:** 3-character Forward Sortation Area (FSA) only. `173,911` rows
  (`93.5%`) have length `3`, `12,081` (`6.5%`) are empty, and `0` rows contain a
  full 6-character postal code. Never use `POSTAL` as the ODA join key.
- **`STREET_DIRECTION` / `STREET_TYPE`:** missing values are empty strings
  (`""`), while StatCan ODA uses `NULL`. Normalize both to a single
  representation.
- **Toronto `STREET_TYPE` codes observed in the Active CSV:** `CRCL` (`1,370`),
  `SQ` (`611`), `GRV` (`381`), `TER` (`270`), `GT` (`191`), `PK` (`140`),
  `HTS` (`120`), `LINE` (`101`), `PATH` (`100`), `HILL` (`76`), `WOOD` (`59`),
  `LANE` (`434`, distinct from `LN`), plus blank `""` (`3,567`). These are the
  main driver of `type_or_dir_mismatch` failures in the pilot.

#### PII Fields

| Field | Evidence / Handling |
| --- | --- |
| `BUILDER_NAME` | Direct business/individual name; drop or mask in post-wall models. |
| `STREET_NUM`, `STREET_NAME`, `STREET_TYPE`, `STREET_DIRECTION` | Address components; needed for the ODA join, then masked in analytics outputs. |
| `POSTAL` | 3-character FSA only; lower re-identification risk than a full postal code, but still treat as location data. |
| `DESCRIPTION` | Free text; incidental PII risk. |

#### Licence & Attribution

Open Government Licence – Toronto. Attribution is required:
`Contains information licensed under the Open Government Licence – Toronto.`
See [Licences & Attribution](#licences--attribution) for the full terms.

#### Anonymized Record Shape

CSV row rendered as JSON; every value is synthetic.

```json
{
  "_id": "1",
  "PERMIT_NUM": "26 000001 BLD",
  "REVISION_NUM": "00",
  "PERMIT_TYPE": "Plumbing(PS)",
  "STRUCTURE_TYPE": "SFD - Semi-Detached",
  "WORK": "Building Permit Related(PS)",
  "STREET_NUM": "123",
  "STREET_NAME": "FAKE",
  "STREET_TYPE": "ST",
  "STREET_DIRECTION": "W",
  "POSTAL": "A0A",
  "GEO_ID": "100000",
  "WARD_GRID": "W0000",
  "APPLICATION_DATE": "2026-01-15",
  "ISSUED_DATE": "2026-01-15",
  "COMPLETED_DATE": null,
  "STATUS": "Inspection",
  "DESCRIPTION": "FAKE WORK DESCRIPTION",
  "CURRENT_USE": "Sfd Semi Detached",
  "PROPOSED_USE": "Sfd Semi Detached",
  "DWELLING_UNITS_CREATED": null,
  "DWELLING_UNITS_LOST": null,
  "EST_CONST_COST": "DO NOT UPDATE OR DELETE THIS INFO FIELD",
  "ASSEMBLY": "0",
  "INSTITUTIONAL": "0",
  "RESIDENTIAL": "0",
  "BUSINESS_AND_PERSONAL_SERVICES": "0",
  "MERCANTILE": "0",
  "INDUSTRIAL": "0",
  "INTERIOR_ALTERATIONS": "0",
  "DEMOLITION": "0",
  "BUILDER_NAME": "FAKE BUILDER INC."
}
```

### Brampton — ArcGIS MapServer (`3521010`)

#### Endpoint & Access

- **Endpoint:**
  `https://maps1.brampton.ca/arcgis/rest/services/BuildingPermit/Building_Permits/MapServer/0`
- ArcGIS Server 11.5 / CIM 3.5.0 on Microsoft IIS 10 / ASP.NET;
  `type: "Feature Layer"`; `capabilities: "Query,Map,Data"`.
- **Live count:** `224,538` records on 2026-12-04; `max(OBJECTID) = 398,767`
  (sparse IDs).
- **CSV snapshot:** `224,426` rows, `max(PROCESSDATE) = 2026-11-27 15:38:59-05`,
  `max(INDATE) = 2026-11-30 00:00:00-05` — a `112`-row export lag versus the
  live service.
- **Geometry:** `esriGeometryPoint`; `sourceSpatialReference` `EPSG:2150` /
  `latestWkid: 2958` (NAD83(CSRS) UTM 17N); service `spatialReference`
  `EPSG:3857`; supports `outSR=4326` and `f=geojson`, `json`, `pbf`.

#### Pagination, Auth & Change Detection

- `maxRecordCount: 1000`; `supportsPagination: true`; `supportsOrderBy: true`;
  `oidField: OBJECTID`.
- `exceededTransferLimit` is `true` on non-final pages and `null` on the final
  page.
- Use keyset pagination:
  `where=OBJECTID > <last_oid>&orderByFields=OBJECTID ASC&resultRecordCount=1000&outSR=4326&f=geojson`.
  Avoid `resultOffset` on live sparse object IDs.
- **Hub CSV caveat:** exports required `strict_mode=false`, `null_padding=true`,
  and `parallel=false` in DuckDB because of embedded quotes/newlines. Use REST
  GeoJSON instead.
- **Headers:** `HTTP/1.1 200 OK`; `ETag` (for example `"2e681a73"`);
  `Cache-Control: must-revalidate,max-age=0,public`; `Vary: Origin`. No
  `Last-Modified` header and no `editingInfo` block. Use `ETag` plus
  `MAX(PROCESSDATE)` / `MAX(INDATE)` or `returnCountOnly=true` for change
  detection.
- Five sequential probes (0.5 s spacing) returned `200 OK` in ~`0.09 s` each
  with no `X-RateLimit-*` or `Set-Cookie` headers.
- **Timezone:** `dateFieldsTimeReference: America/New_York`
  (`respectsDaylightSaving: true`, `datesInUnknownTimezone: false`). Date fields
  return epoch milliseconds in JSON/GeoJSON.

#### Schema

| Field | ESRI Type | Length | Notes |
| --- | --- | --- | --- |
| `OBJECTID` | `esriFieldTypeOID` | — | Sparse; keyset pagination key. |
| `GIS_ID` | `Double` | — | Internal GIS identifier. |
| `ADDRESS` | `String` | `1073741822` | Street address; PII-bearing. |
| `FOLDERRSN` | `Double` | — | Folder/record serial number. |
| `PERMITNUMBER` | `String` | `18` | Permit number. |
| `SUBDESC` | `String` | `80` | Permit subtype; free text. |
| `WORKDESC` | `String` | `80` | Work description; free text. |
| `ISSUEDATE` | `Date` | — | Epoch ms in JSON/GeoJSON. |
| `INDATE` | `Date` | — | Intake date; epoch ms. |
| `STATUSDESC` | `String` | `80` | Status description. |
| `PROCESSDATE` | `Date` | — | Last processing date; epoch ms. |
| `BUILDER` | `String` | `150` | Builder name; PII-bearing. |
| `CONTRACTOR` | `String` | `150` | Contractor name; PII-bearing. |
| `EXPIRYDATE` | `Date` | — | Expiry date; epoch ms. |
| `GFA` | `String` | `2000` | Numeric-looking string, not numeric. |
| `SECOND_UNIT` | `String` | `2000` | Numeric-looking string. |
| `BEDROOMS` | `String` | `2000` | Numeric-looking string. |
| `STOREYS` | `String` | `2000` | Numeric-looking string. |
| `DWELLINGS` | `String` | `2000` | Numeric-looking string. |
| `SHAPE` | `esriFieldTypeGeometry` | — | Native point geometry (`esriGeometryPoint`). |

#### PII Fields

| Field | Populated (224,426-row CSV) | Handling |
| --- | ---: | --- |
| `BUILDER` | `77,714` (`34.6%`) | Drop or mask in post-wall models. |
| `CONTRACTOR` | `78,266` (`34.9%`) | Drop or mask in post-wall models. |
| `ADDRESS` | — | Location PII; mask in analytics outputs. |
| `SUBDESC`, `WORKDESC` | — | Free text; incidental PII risk. |

#### Licence & Attribution

Creative Commons Attribution 4.0 International (CC BY 4.0), copyright
`City of Brampton`. Attribution must credit the City of Brampton, link to the
CC BY 4.0 deed, and indicate changes made. See
[Licences & Attribution](#licences--attribution).

#### Anonymized Record Shape

GeoJSON feature; every value is synthetic.

```json
{
  "type": "Feature",
  "geometry": { "type": "Point", "coordinates": [-79.38, 43.6] },
  "properties": {
    "OBJECTID": 100001,
    "GIS_ID": 100001,
    "ADDRESS": "123 FAKE ST",
    "FOLDERRSN": 100001,
    "PERMITNUMBER": "26 000001 000 00",
    "SUBDESC": "Single Family Detached",
    "WORKDESC": "Alteration (Renovation)",
    "ISSUEDATE": null,
    "INDATE": 1768435200000,
    "STATUSDESC": "Applied",
    "PROCESSDATE": null,
    "BUILDER": "FAKE BUILDER INC.",
    "CONTRACTOR": "FAKE CONTRACTOR LTD.",
    "EXPIRYDATE": null,
    "GFA": null,
    "SECOND_UNIT": null,
    "BEDROOMS": null,
    "STOREYS": null,
    "DWELLINGS": null
  }
}
```

### Kitchener — ArcGIS Online FeatureServer (`3530013`)

#### Endpoint & Access

- **Endpoint:**
  `https://services1.arcgis.com/qAo1OsXi67t7XgmS/arcgis/rest/services/Building_Permits/FeatureServer/0`
- Service name `Building Permit`; `capabilities: "Query,Extract"`.
- **Count:** `76,633` records; exact match between `returnCountOnly=true`,
  `MAX(OBJECTID) = 76633`, and the Hub CSV.
- **Geometry:** `esriGeometryPoint`; native extent `spatialReference` `EPSG:26917`
  (NAD83 UTM 17N); `sourceSpatialReference: null`; supports `outSR=4326`
  (returns ~13-decimal WGS84 coordinates) and `f=geojson`, `json`, `pbf`.

#### Pagination, Auth & Change Detection

- `maxRecordCount: 2000` (`standardMaxRecordCount: 16000`);
  `supportsPagination: true`; `supportsOrderBy: true`; `oidField: OBJECTID`.
- `exceededTransferLimit` is `true` on non-final pages and `null` on the final
  page; `0` rows are returned past `COUNT`.
- **Rebuild caveat:** sampling `ORDER BY OBJECTID DESC LIMIT 100` returned
  permits spanning `ISSUE_YEAR` 2001–2026 (peaking in 2019) and heavily
  clustered by `PERMIT_TYPE`. Kitchener rebuilds the FeatureServer layer,
  grouping/reassigning `OBJECTID`s rather than appending monotonically by date.
  Use `OBJECTID > <last_oid>` only for a single-run full-snapshot crawl, never
  as a cross-run incremental watermark.
- **Hub CSV pitfalls:** exports required `strict_mode=false`,
  `null_padding=true`, and `parallel=false`, and rewrote canonical field names
  to display aliases (for example `"Permit Type"`, `"Contractor Contact"`,
  `"Issued By"`). Use REST GeoJSON.
- **Freshness:** `editingInfo.lastEditDate`, `dataLastEditDate`, and
  `schemaLastEditDate` all equal `1793346897896` (`Fri, 30 Oct 2026 07:54:57
  GMT`), matching HTTP `Last-Modified`. The feed was ~5 weeks stale on
  2026-12-04 despite daily-update portal framing — a key Phase 4 freshness
  alert.
- **Headers:** `ETag: sd278110_521494747`;
  `Cache-Control: public, max-age=30, s-maxage=30`;
  `x-esri-query-supports-response-cache: False`; `vary: X-Esri-Authorization`.
- **ArcGIS Online Request Units (RU):** no standard `X-RateLimit-*` headers, but
  responses expose `x-esri-org-request-units-per-min: usage=10;max=6000` and
  `x-esri-query-request-units: 3` on a 5-row, 1-field probe. Five sequential
  probes (0.5 s spacing) returned `HTTP/2 200` in `0.17–0.26 s`. Parse and
  respect the RU budget; pace full `outFields=*` pages conservatively.
- **Timezone:** `dateFieldsTimeReference: Etc/UTC`
  (`respectsDaylightSaving: false`); date fields return epoch milliseconds.

#### Schema

| Field | ESRI Type | Notes |
| --- | --- | --- |
| `OBJECTID` | `esriFieldTypeOID` | Rebuild-prone (contiguous 1..N); single-run keyset only. |
| `PARCELID` | `Double` | Parcel identifier; location-linked. |
| `PERMITNO` | `String` | Permit number. |
| `FOLDERRSN` | `Integer` | Folder/record serial number. |
| `PERMIT_TYPE` | `String` | Includes non-structural permit categories. |
| `PERMIT_TYPE_CODE` | `String` | Short code. |
| `ROLL_NO` | `String` | Assessment roll number; PII-bearing. |
| `FOLDERNAME` | `String` | Street address; PII-bearing. |
| `LEGAL_DESCRIPTION` | `String` | Legal description; location-linked. |
| `PERMIT_STATUS` | `String` | Status label. |
| `STATUS_CODE` | `String` | Status code. |
| `APPLICATION_DATE` | `Date` | Epoch ms in JSON/GeoJSON. |
| `ISSUE_DATE` | `Date` | Epoch ms. |
| `FINAL_DATE` | `Date` | Epoch ms. |
| `EXPIRY_DATE` | `Date` | Epoch ms. |
| `ISSUE_YEAR` | `Double` | Year of issue. |
| `ISSUED_BY` | `String` | Municipal staff name; PII-bearing. |
| `SUB_WORK_TYPE` | `String` | Sub-work classification. |
| `WORK_TYPE` | `String` | Work classification. |
| `WORK_CODE` | `Integer` | Work code. |
| `PERMIT_DESCRIPTION` | `String` | Free text; incidental PII risk. |
| `CONSTRUCTION_VALUE` | `Double` | Numeric value. |
| `TOTAL_UNITS` | `String` | Numeric-looking string. |
| `UNITS_CREATED` | `String` | Numeric-looking string. |
| `UNITS_LOST` | `String` | Numeric-looking string. |
| `UNITS_NET_CHANGE` | `Double` | Numeric. |
| `REAR_YARD_RQRD` | `String` | Yard requirement. |
| `LEFT_SIDE_YARD_RQRD` | `String` | Yard requirement. |
| `RIGHT_SIDE_YARD_RQRD` | `String` | Yard requirement. |
| `SPECIAL_CONDITIONS` | `String` | Free text; incidental PII risk. |
| `OWNERS` | `String` | Currently `0%` populated; drop/mask defensively. |
| `APPLICANT` | `String` | Applicant name; PII-bearing. |
| `CONTRACTOR` | `String` | Contractor name; PII-bearing. |
| `CONTRACTOR_CONTACT` | `String` | Contractor contact; PII-bearing. |
| `EXTRACTION_DATE` | `Date` | Epoch ms. |
| `PERMIT_FEE` | `Double` | Numeric. |
| `STATCANGROSSAREA_M2` | `String` | Numeric-looking string. |
| `EXISTING_GFA_M2` | `String` | Numeric-looking string. |
| `PROPOSED_GFA` | `String` | Numeric-looking string. |
| `TOTAL_GFA_M2` | `String` | Numeric-looking string. |
| `OCCUPANCY_PERMITTED_DT` | `Date` | Epoch ms. |
| `ROWHOUSE_UNITS_CREATED` | `String` | Numeric-looking string. |
| `STOREYS_PROPOSED` | `String` | Numeric-looking string. |
| `GFA_GROUPC_CONSTR_SQFT` | `String` | Numeric-looking string. |
| `NEW_FLOOR_AREA_SQFT` | `String` | Numeric-looking string. |

#### Permit-Type Distribution

Top 15 `PERMIT_TYPE` values out of `76,633` rows. Phase 3 Core must classify or
exclude non-structural permits.

| `PERMIT_TYPE` | Rows |
| --- | ---: |
| Residential Building (House) | 18,606 |
| Residential Accessory (1 or 2 units) | 9,904 |
| Residential Alteration | 9,375 |
| Residential Building (Multi) | 8,482 |
| Non-Residential Alteration | 6,243 |
| Plumbing | 5,016 |
| zzRepeat Residential Building | 3,940 |
| Residential Building Permit | 3,674 |
| Permanent Sign Permits | 2,117 |
| Residential Garage/Carport (1 or 2 units) | 1,359 |
| Residential Accessory (3 or More) | 1,034 |
| Residential Demolition | 828 |
| Garden Centre/Tent | 818 |
| Commercial Building | 798 |
| Industrial/Commercial/Institutional Building Permit | 702 |

#### PII Fields

| Field | Populated (76,633 rows) | Handling |
| --- | ---: | --- |
| `ISSUED_BY` | `76,628` (`99.99%`) | Municipal staff names; drop or mask. |
| `APPLICANT` | `76,579` (`99.9%`) | Drop or mask. |
| `CONTRACTOR` | `38,445` (`50.2%`) | Drop or mask. |
| `CONTRACTOR_CONTACT` | `38,445` (`50.2%`) | Drop or mask. |
| `OWNERS` | `0` (`0%`) | Still drop/mask defensively in case upstream populates it later. |
| `FOLDERNAME` | — | Street address; mask. |
| `ROLL_NO` | — | Assessment roll number; mask. |
| `LEGAL_DESCRIPTION` | — | Location-linked; mask in analytics outputs. |
| `PERMIT_DESCRIPTION`, `SPECIAL_CONDITIONS` | — | Free text; incidental PII risk. |

#### Licence & Attribution

Open Government Licence – The Corporation of the City of Kitchener v1.0.
Attribution is optional; recommended text:
`Contains information licensed under the Open Government Licence - The Corporation of the City of Kitchener.`
See [Licences & Attribution](#licences--attribution).

#### Anonymized Record Shape

GeoJSON feature; every value is synthetic.

```json
{
  "type": "Feature",
  "geometry": { "type": "Point", "coordinates": [-79.38, 43.6] },
  "properties": {
    "OBJECTID": 100001,
    "PARCELID": 10000001,
    "PERMITNO": "26000001",
    "FOLDERRSN": 100001,
    "PERMIT_TYPE": "Permanent Sign Permits",
    "PERMIT_TYPE_CODE": "PS",
    "ROLL_NO": "000000000000000XXXX",
    "FOLDERNAME": "123 FAKE ST",
    "LEGAL_DESCRIPTION": null,
    "PERMIT_STATUS": "Closed",
    "STATUS_CODE": "2",
    "APPLICATION_DATE": 1768435200000,
    "ISSUE_DATE": 1768521600000,
    "FINAL_DATE": 1771113600000,
    "EXPIRY_DATE": null,
    "ISSUE_YEAR": 2026,
    "ISSUED_BY": "FAKEFAKERSON",
    "SUB_WORK_TYPE": "Single Sign",
    "WORK_TYPE": null,
    "WORK_CODE": null,
    "PERMIT_DESCRIPTION": "1 FASCIA",
    "CONSTRUCTION_VALUE": null,
    "TOTAL_UNITS": null,
    "UNITS_CREATED": "0",
    "UNITS_LOST": null,
    "UNITS_NET_CHANGE": 0,
    "REAR_YARD_RQRD": null,
    "LEFT_SIDE_YARD_RQRD": null,
    "RIGHT_SIDE_YARD_RQRD": null,
    "SPECIAL_CONDITIONS": "1 FASCIA SIGN COMPLIES. MINIMUM SEPARATION 0.3M.",
    "OWNERS": null,
    "APPLICANT": "FAKE MCFAKEY :SIGNS FAKE CO",
    "CONTRACTOR": null,
    "CONTRACTOR_CONTACT": null,
    "EXTRACTION_DATE": 1771200000000,
    "PERMIT_FEE": null,
    "STATCANGROSSAREA_M2": null,
    "EXISTING_GFA_M2": null,
    "PROPOSED_GFA": null,
    "TOTAL_GFA_M2": null,
    "OCCUPANCY_PERMITTED_DT": null,
    "ROWHOUSE_UNITS_CREATED": null,
    "STOREYS_PROPOSED": null,
    "GFA_GROUPC_CONSTR_SQFT": null,
    "NEW_FLOOR_AREA_SQFT": null
  }
}
```

## Cross-City Contract Summary

This table maps the verified facts to the committed `ingestion/config/cities.yaml`
entries. The contract identifiers (`adapter_type`, `pagination.mode`,
`geometry_mode`, and `license.license_id`) are validated by
`contracts/cities.schema.json`; the platform and licence facts above are the
source of truth.

| Contract field | Toronto | Brampton | Kitchener |
| --- | --- | --- | --- |
| `adapter_type` | `ckan_static_csv` | `arcgis_rest_geojson` | `arcgis_rest_geojson` |
| `resource_selection` | Pinned `resource_id` per feed; `historical` disabled by default; `resource_name` is diagnostic only | n/a | n/a |
| `csduid` | `3520005` | `3521010` | `3530013` |
| `geometry_mode` | `oda_geocode` | `native_point` | `native_point` |
| `pagination.mode` | `single_file` | `oid_keyset_snapshot` | `oid_keyset_snapshot` |
| `pagination.max_record_count` | n/a (single static file) | `1000` | `2000` |
| `change_detection.signals` | `package_show` `last_modified` + static CSV `ETag` / `Last-Modified` | `ETag` + `MAX(PROCESSDATE)` / `MAX(INDATE)` or `returnCountOnly=true` | `editingInfo.dataLastEditDate` + `ETag` / `Last-Modified` |
| `source_timezone` | `America/Toronto` (ISO date strings) | `America/New_York` | `Etc/UTC` |
| `pii_fields` | `BUILDER_NAME`; address components; `POSTAL`; `DESCRIPTION` | `BUILDER`; `CONTRACTOR`; `ADDRESS`; `SUBDESC` / `WORKDESC` | `ISSUED_BY`; `APPLICANT`; `CONTRACTOR`; `CONTRACTOR_CONTACT`; `OWNERS`; `FOLDERNAME`; `ROLL_NO`; `LEGAL_DESCRIPTION`; `PERMIT_DESCRIPTION`; `SPECIAL_CONDITIONS` |
| `permit_type_handling` | Classify/exclude trade and sub-permits such as `Plumbing(PS)`. | Classify `SUBDESC` / `WORKDESC`; no exclusions identified in this probe. | Classify/exclude `Permanent Sign Permits`, `Plumbing`, `Garden Centre/Tent`, legacy `zzRepeat Residential Building`, and similar non-structural rows. |
| `rate_limit_strategy` | No standard rate-limit headers; 0.5 s spacing observed. | No standard rate-limit headers; 0.5 s spacing observed. | Parse `x-esri-org-request-units-per-min` and `x-esri-query-request-units`; pace full pages conservatively. |
| `license.license_id` | `ogl-toronto` | `cc-by-4.0` | `ogl-kitchener-1.0` |

`permit_type_handling` is Phase 3 behavior rather than a separate `cities.yaml`
key. Pacing is encoded in `pagination.interval_ms`; Kitchener also declares its
request-unit headers under `pagination.ru_headers`.

## Spatial Overlap Pilot — Toronto

### Method

- Loaded Toronto ODB (`csduid = '3520005'`, `567,869` polygons across 2 of 3
  Ontario shards) with `ST_Force2D(geom)` and an RTREE index.
- Loaded Toronto ODA (`csduid = '3520005'`, `527,026` rows) and deduplicated by
  normalized `(street_no, str_name_pcs, norm_type, norm_dir)` using
  `AVG(longitude)` / `AVG(latitude)`.
- Deterministic hash sample: `500` Active + `500` Cleared rows ordered by
  `hash(PERMIT_NUM || '|' || COALESCE(REVISION_NUM, ''))`.
- Joined permits via exact parsed address components first, then a reconstructed
  `full_street_key` fallback.
- Reprojected `EPSG:4326` → `EPSG:3347` with `always_xy := true`. Verified
  projected Toronto bounds: `X ∈ [7,203,312.16, 7,241,360.78]`,
  `Y ∈ [919,722.70, 950,814.07]`.
- Ran `ST_Contains(odb.geom, pt)`, then a `15 m` `ST_DWithin` fallback with
  deterministic tie-breaking: `ORDER BY ST_Distance(o.geom, pt), o.odb_id`.

### Directional Token Profile

This closes the Ticket #43 open item on `str_dir_pcs`.

| Side | `NULL` | `""` | `W` | `E` | `N` | `S` | `NW` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Toronto ODA (`527,026` rows) | 496,460 | 0 | 15,586 | 11,379 | 2,256 | 1,343 | 2 |
| Toronto permit sample (`1,000` rows) | 0 | 881 | 80 | 35 | 4 | 0 | 0 |

Takeaway: both sides use compact directional tokens, but normalization must
coalesce empty string and `NULL` and preserve two-letter directions (`NW`, `NE`,
`SW`, `SE`).

### Funnel Results

| Feed | ODA match mode | Spatial status | Rows | `ST_DWithin` multi-polygon ties | Avg `ST_DWithin` distance (m) |
| --- | --- | --- | ---: | ---: | ---: |
| Active | `exact_parsed` | `odb_contains` | 410 | 0 | — |
| Active | `full_street_fallback` | `odb_contains` | 2 | 0 | — |
| Active | `exact_parsed` | `odb_dwithin_15m` | 34 | 23 | 3.69 |
| Active | `exact_parsed` | `unmatched_greenfield` | 20 | 0 | — |
| Active | `unmatched_oda` | `unmatched_oda` | 34 | 0 | — |
| Cleared | `exact_parsed` | `odb_contains` | 407 | 0 | — |
| Cleared | `full_street_fallback` | `odb_contains` | 6 | 0 | — |
| Cleared | `exact_parsed` | `odb_dwithin_15m` | 38 | 28 | 4.01 |
| Cleared | `full_street_fallback` | `odb_dwithin_15m` | 1 | 0 | 7.34 |
| Cleared | `exact_parsed` | `unmatched_greenfield` | 13 | 0 | — |
| Cleared | `full_street_fallback` | `unmatched_greenfield` | 1 | 0 | — |
| Cleared | `unmatched_oda` | `unmatched_oda` | 34 | 0 | — |

### Aggregate Summary

- **ODA geocode rate:** `932 / 1,000` (`93.2%`: `922` exact parsed, `10`
  full-street fallback); `68` unmatched (`6.8%`).
- **End-to-end ODB match rate:** `898 / 1,000` (`89.8%`; `96.4%` of
  ODA-geocoded rows) = `825` `ST_Contains` (`82.5%`) + `73` `ST_DWithin`
  (`7.3%`).
- **Multi-polygon ties:** `51 / 73` (`69.9%`) of `15 m` `ST_DWithin` matches
  intersected more than one ODB polygon (`23/34` Active, `28/39` Cleared).
  Deterministic closest-distance tie-breaking is mandatory.
- **Greenfield signal:** `34 / 1,000` (`3.4%`), higher in Active (`20/500`,
  `4.0%`) than Cleared (`14/500`, `2.8%`).
- **Active (`500`):** `466` ODA (`464` exact, `2` fallback); `34` unmatched;
  `412` `ST_Contains`; `34` `ST_DWithin`; `20` greenfield.
- **Cleared (`500`):** `466` ODA (`458` exact, `8` fallback); `34` unmatched;
  `413` `ST_Contains`; `39` `ST_DWithin`; `14` greenfield.

### Unmatched ODA Failure Modes

| Failure mode | Total | Active | Cleared | Notes |
| --- | ---: | ---: | ---: | --- |
| `street_name_not_in_oda` | 32 | 16 | 16 | Post-ODA-v1 streets, `ST`/`SAINT`, ordinal and spelling variants. |
| `non_numeric_street_no` | 14 | 6 | 8 | Ranges or alphanumerics such as `100-104` and `12A`. |
| `type_or_dir_mismatch` | 12 | 7 | 5 | Unmapped Toronto `STREET_TYPE` codes and blank types. |
| `street_in_oda_number_missing` | 7 | 3 | 4 | New infill / lot splits absent from ODA. |
| `name_punctuation_or_spacing` | 3 | 2 | 1 | Normalization gaps. |
| `missing_no_or_name` | 0 | 0 | 0 | — |

The `type_or_dir_mismatch` rows are consistent with the unmapped Toronto
`STREET_TYPE` codes listed in the Toronto schema section. The full-street
fallback rescued `2` Active `ST_Contains`, `6` Cleared `ST_Contains`, `1`
Cleared `ST_DWithin` at `7.34 m`, and `1` Cleared greenfield row.

## Lightweight Coverage — Brampton & Kitchener

Method: `100` GeoJSON rows per city via `ORDER BY OBJECTID DESC`, `outSR=4326`
→ `EPSG:3347`, then `ST_Contains` followed by `15 m` `ST_DWithin`.

| City | `csduid` | ODB polygons | ODA rows | Sample | `ST_Contains` | `15 m` `ST_DWithin` | ODB match | Unmatched |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Brampton | `3521010` | 215,819 | 340,187 | 100 | 95 | 4 | `99%` | `1%` |
| Kitchener | `3530013` | 122,837 | 188,268 | 100 | 42 | 37 | `79%` | `21%` |

Both samples had `100/100` non-null, valid points. Brampton's single miss was
not individually diagnosed. Kitchener's heavy `ST_DWithin` share (`37%` vs.
Brampton's `4%`) reflects parcel-centroid/frontage geocoding and directly
validates the `15 m` fallback.

### Kitchener Miss Diagnostics

All `21` misses were within `500 m` of ODB.

| Category | Rows | Distance to nearest ODB | Notes |
| --- | ---: | --- | --- |
| `Permanent Sign Permits` | 16 | `15.1–101.2 m` | Fascia/roadside pylon signs; not building footprints. |
| `Non-Residential Demolition` | 3 | `16.9–118.4 m` | 2011/2020/2022 demolitions; footprints absent from ODB. |
| `Residential Building (Multi)` | 1 | `34.6 m` | 2025 permit; true post-ODB greenfield. |
| `Other Building Approvals` | 1 | `31.3 m` | 2024 approval. |

### Interpretation

- Native geometry is viable for both ArcGIS cities: Brampton `99%` and
  Kitchener `79%` ODB match on a 100-row spot-check.
- Kitchener's misses are dominated by non-structural permit types; Phase 3
  should classify or exclude them before treating a spatial miss as a data
  quality failure.
- Demolition permits can legitimately miss ODB because the building footprint
  no longer exists.
- A small greenfield share is expected in any current permit feed.

## Join, Ingestion & Normalization Notes (Phases 2 & 3)

1. **CRS policy:** request `outSR=4326` from ArcGIS and reproject
   `EPSG:4326` → `EPSG:3347` deterministically in DuckDB Core with
   `always_xy := true`. Do not rely on per-city ESRI server datum transforms
   for the canonical spatial key.
2. **Toronto is ODA-first:** bypass `GEO_ID` and join on normalized address
   components. Toronto has a single ODA provider (`1.01` rows/group), so the
   ODA deduplication path is clean.
3. **Brampton and Kitchener are native-point cities:** using their
   `esriGeometryPoint` feeds bypasses the dual-provider ODA deduplication that
   would otherwise be required (`City of Brampton` + `Regional Municipality of
   Peel`; `Region of Waterloo` + `The Corporation of the City of Kitchener`).
4. **Deduplicate Toronto Active vs. Cleared:** `1,279` `(PERMIT_NUM,
   REVISION_NUM)` pairs appear in both. Tag `_source_feed` and choose a
   deterministic precedence rule (for example, Cleared wins, or latest status
   date wins). The precedence rule was not profiled in Phase 0.
5. **Clean `EST_CONST_COST` before casting:** strip the
   `"DO NOT UPDATE OR DELETE THIS INFO FIELD"` sentinel, handle `NULL`, and
   remove thousands separators.
6. **Never join on Toronto `POSTAL`:** it is a 3-character FSA, not a full
   postal code.
7. **Classify permit types before spatial scoring:** Toronto includes trade
   sub-permits such as `Plumbing(PS)`; Kitchener includes signs, plumbing,
   garden centres/tents, and legacy `zzRepeat` rows; Brampton exposes
   `SUBDESC` / `WORKDESC`.
8. **Kitchener `OBJECTID` is not an incremental watermark:** layer rebuilds
   reassign/group object IDs. Use keyset pagination only for a single-run
   snapshot and use `editingInfo.dataLastEditDate` plus `ETag` / `Last-Modified`
   for cross-run change detection.
9. **Brampton `OBJECTID` is sparse:** keyset pagination avoids offset drift and
   O(n) scans; `resultOffset` is not appropriate for live data.
10. **Respect Kitchener RU budgets:** parse
    `x-esri-org-request-units-per-min` and `x-esri-query-request-units`; pace
    full `outFields=*` pages conservatively.
11. **Change detection:** Toronto uses `package_show` plus static CSV
    `ETag` / `Last-Modified`; Brampton uses `ETag` plus
    `MAX(PROCESSDATE)` / `MAX(INDATE)`; Kitchener uses
    `editingInfo.dataLastEditDate` plus `ETag` / `Last-Modified`.
12. **Timezones:** Toronto dates are ISO date strings; Brampton is
    `America/New_York`; Kitchener is `Etc/UTC`. ArcGIS date fields arrive as
    epoch milliseconds.
13. **Coordinate precision:** ArcGIS `outSR=4326` returns roughly 13 decimal
    places; StatCan ODA truncates to 5 decimal places (about `1.1 m` at Ontario
    latitudes). The `15 m` `ST_DWithin` fallback absorbs ODA's ~`1.1 m`
    truncation offset on narrow footprints.

## Fixture Implications (Phase 0)

- Use the anonymized record shapes above as templates, but populate every
  fixture with 100% synthetic values (`123 FAKE ST`, `X0X 0X0`, synthetic
  permit IDs, Lake Ontario coordinates, synthetic names).
- Never sample raw municipal rows into fixtures, tests, or documentation.
- The committed Phase 0 fixtures live in `tests/fixtures/municipal/`:
  `toronto_building_permits.csv`, `brampton_building_permits.geojson`, and
  `kitchener_building_permits.geojson`.
- Synthetic ODB geometry uses WGS84 GeoJSON in the Phase 0 fixture; synthetic
  permit and ODA points use `EPSG:4326`.
- Useful fixture cases: Toronto `EST_CONST_COST` sentinel and thousands
  separators, 3-character `POSTAL`, empty-string vs. `NULL` directions,
  Active/Cleared overlap; Brampton epoch-ms dates and string-typed numeric
  fields; Kitchener string/double mixed numeric fields and non-structural
  `PERMIT_TYPE` values.

## Licences & Attribution

| City | Licence | Required attribution | Key terms |
| --- | --- | --- | --- |
| Toronto | Open Government Licence – Toronto | `Contains information licensed under the Open Government Licence – Toronto.` | Free to copy, modify, publish, adapt, and distribute for any lawful purpose. Attribution required, with a link where possible. Rights terminate automatically on non-compliance. Excludes personal information, records exempt under Ontario MFIPPA / PHIPA 2004, third-party rights, official crests/logos, and patents/trademarks. |
| Brampton | Creative Commons Attribution 4.0 International (CC BY 4.0) | Credit `City of Brampton`; link to the CC BY 4.0 deed; indicate changes made. | Irrevocable; allows sharing and adaptation, including commercially. Requires attribution, a licence link, an indication of changes, and no additional legal or technological restrictions. Includes a privacy/publicity/moral-rights notice. |
| Kitchener | Open Government Licence – The Corporation of the City of Kitchener v1.0 | `Contains information licensed under the Open Government Licence - The Corporation of the City of Kitchener.` (optional) | Worldwide, royalty-free, perpetual, non-exclusive; commercial use permitted. Attribution optional. Excludes personal information / records not accessible under MFIPPA (§2), third-party rights, crests/logos, and IP/trademarks. Governed by the licence version in force at the access date. |
| Mississauga | Custom City of Mississauga Terms of Use | Rejected. | Revocable at will without notice; requires downstream recipients to be bound by Mississauga's terms (incompatible with CC BY 4.0's "no additional restrictions" clause); mandatory prompt error reporting; broad user indemnity; City may require credit removal. |

Licence URLs:

- Open Government Licence – Canada: `https://open.canada.ca/en/open-government-licence-canada`
- Open Government Licence – Toronto: `https://open.toronto.ca/open-data-licence/`
- CC BY 4.0 deed: `https://creativecommons.org/licenses/by/4.0/`
- Open Government Licence – The Corporation of the City of Kitchener v1.0:
  `https://www.kitchener.ca/council-and-city-administration/data-and-maps/open-data-licence/`

## Downstream Implications

- **`cities.yaml`:** `ingestion/config/cities.yaml` encodes the
  [Cross-City Contract Summary](#cross-city-contract-summary) values:
  `adapter_type`, `csduid`, `geometry_mode`, `pagination`, `change_detection`,
  `source_timezone`, `pii_fields`, and `license`. Toronto's CKAN feeds also pin
  `resource_id`, optional diagnostic `resource_name`, and per-feed `enabled`.
  The file is validated against `contracts/cities.schema.json`.
- **Attribution (`docs/attribution.md`):** the consolidated, config-synced
  licence reference now exists. It carries the exact attribution strings and
  licence clauses from [Licences & Attribution](#licences--attribution),
  including Brampton's change-indication requirement and Kitchener's optional
  attribution. See [`docs/attribution.md`](../attribution.md).
- **Phase 2 adapters:** `CkanStaticCsvAdapter`
  (`src/canadian_buildings/ingest/municipal/ckan.py`) for Toronto and
  `ArcgisGeoJsonAdapter` (`src/canadian_buildings/ingest/municipal/arcgis.py`)
  for Brampton and Kitchener. Both write `<city>_permits_raw`; the ArcGIS
  adapter requests `outSR=4326` (`ArcgisEndpoint.out_sr`) and leaves canonical
  reprojection to DuckDB Core.
- **Phase 3 Core:** deduplicate Toronto Active/Cleared, clean
  `EST_CONST_COST`, classify non-structural permit types, and apply
  `ST_Contains` then `15 m` `ST_DWithin` with deterministic tie-breaking. When
  the optional `historical` feed is enabled, archive rows carry the archive
  `_source_url` so Phase 3 can deduplicate them against Cleared.
- **Phase 4 observability:** alert on Kitchener staleness (the feed was ~5 weeks
  stale on 2026-12-04) and on missing/unchanged Toronto and Brampton
  validators.

## Not Tested in Phase 0

- Live conditional `304 Not Modified` behavior for `If-None-Match` /
  `If-Modified-Since` was not exercised.
- Full-page `resultRecordCount=2000` with `outFields=*` was not benchmarked for
  Kitchener RU cost; only a 5-row, 1-field probe (`3` RU against `max=6000`
  RU/min) was measured.
- The `1,279` Toronto Active/Cleared overlaps were counted, not profiled for
  timestamp/status precedence.
- Brampton `ETag` behavior across layer rebuilds and the absence of
  `Last-Modified` were noted, not tested over multiple refresh cycles.
- No live rate-limit saturation or long-run pagination test was run for any
  city.
- Socrata, Ottawa, and Hamilton were not surveyed.
- Phase 0 wrote no production HTTP adapters or SQLMesh normalization models.
  The Phase 2 source ingest adapters now exist (see
  [Downstream Implications](#downstream-implications)), and the `cities.yaml`
  entries are committed.

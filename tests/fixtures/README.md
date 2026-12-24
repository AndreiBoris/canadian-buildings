# Offline Fixtures

Small, plain-text, 100% fabricated fixtures for offline CI. They mirror the raw
shapes documented in
[`docs/data-sources/statcan.md`](../../docs/data-sources/statcan.md) and
[`docs/data-sources/municipal.md`](../../docs/data-sources/municipal.md).

## Layout

| Path | Source | Format | Notes |
| --- | --- | --- | --- |
| `statcan/statcan_odb_v3_on.geojson` | `statcan_odb_v3_on` | GeoJSON polygons | WGS84 text simplification of the real EPSG:3347 GeoPackage |
| `statcan/statcan_oda_v1_on.csv` | `statcan_oda_v1_on` | CSV | Raw ODA columns, EPSG:4326 points |
| `municipal/toronto_building_permits.csv` | `toronto_building_permits` | CSV | Raw Toronto CKAN columns |
| `municipal/brampton_building_permits.geojson` | `brampton_building_permits` | GeoJSON points | Raw Brampton ArcGIS columns |
| `municipal/kitchener_building_permits.geojson` | `kitchener_building_permits` | GeoJSON points | Raw Kitchener ArcGIS columns |
| `transactions/property_transactions.jsonl` | `property_transactions` | JSONL | Static transaction-stream event fixtures |

## Toronto CKAN resource selection

`municipal/toronto_building_permits.csv` is the single synthetic fixture used by
`--offline`. It represents the raw Toronto permit shape and does not encode CKAN
package metadata. The live adapter selects each feed by the `resource_id` pinned
in `ingestion/config/cities.yaml`; it never matches on resource name,
description, URL text, or timestamps. Offline tests exercise that selection with
mocked `package_show` responses.

The historical 2000-2016 archive is a disabled `historical` feed with no
committed fixture. Enabling it is an opt-in backfill; archive rows carry the
archive `_source_url` for Phase 3 deduplication against Cleared. It does not
change the default `--offline` run.

## Synthetic policy

Every value is unmistakably fabricated:

- Addresses use `123 FAKE ST`, `456 SAMPLE AVE`, `789 EXAMPLE RD`.
- Postal codes use `X0X` (Toronto FSA) or `X0X 0X0`.
- People and companies use `FAKE`, `SAMPLE`, `EXAMPLE`, `PLACEHOLDER`, or
  `FICTIONAL` names.
- Coordinates sit around Lake Ontario at `43.50, -79.20`.
- ODB `id` values are low-entropy sequential hex strings, not real StatCan IDs.

No raw StatCan, municipal, or transaction records are sampled into these files.
ODB descriptive metadata uses `..` placeholders to mirror StatCan's
missing-value convention.

## Source ingest vs transaction stream

Source ingest (StatCan and municipal) fixtures keep the raw upstream shape and
do not add ingestion-envelope columns. The transaction stream
(`property_transactions`) includes `_data_origin`, `_source_id`, and `_batch_id`
because they are part of the v1 event contract.

## Spatial cases

The StatCan fixtures cover:

- one ODA point inside an ODB polygon,
- one ODA point roughly 8 m outside an ODB polygon edge (inside the 15 m
  fallback buffer),
- one ODA point more than 50 m from every ODB polygon (greenfield).

The Brampton and Kitchener native points are aligned to their city ODB polygons
and cover the same inside, buffer, and greenfield cases.

## CRS note

Real ODB v3 is a `MultiPolygon Z` GeoPackage in EPSG:3347. The Phase 0 fixture
is a 2D WGS84 GeoJSON simplification so it stays plain text, diffable, and
readable without a GIS tool. Real ODA is already EPSG:4326 CSV.

## PII fields

The v1 PII surface is `owner_id`, `grantors[].name`, `grantees[].name`, and
`grantees[].email`. Emails use the reserved `.invalid` TLD
(`@example.invalid`), and owner IDs use the unmistakable `owner-fixture-*`
prefix. `phone`, `mailing_address`, and `tax_roll_id` remain deferred to a later
schema-migration exercise.

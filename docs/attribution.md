---
doc_authority: intent
---

# Open-Data Licence and Attribution Reference

This document is the consolidated attribution reference for every federal and
municipal source in the ingestion configuration. It records the exact licence
identifiers, licence URLs, required attribution text, and change-indication
obligations that downstream tables, maps, and reports must honour.

It is a reference, not a substitute for the linked licence text. If a source's
terms change, update the ingestion config first, then this document; the
offline sync test enforces the match.

## Source of truth

The attribution values below come from the validated ingestion config:

| Config file | Sources |
| --- | --- |
| [`ingestion/config/federal_sources.yaml`](../ingestion/config/federal_sources.yaml) | `statcan_odb_v3_on`, `statcan_oda_v1_on` |
| [`ingestion/config/cities.yaml`](../ingestion/config/cities.yaml) | `toronto_building_permits`, `brampton_building_permits`, `kitchener_building_permits` |

`project_dim_data_sources(load_ingestion_config())` merges both files into
`dim_data_sources` rows. The row shape is defined by
[`contracts/dim_data_sources.schema.json`](../contracts/dim_data_sources.schema.json),
and [`tests/docs/test_attribution_sync.py`](../tests/docs/test_attribution_sync.py)
fails when this document drifts from the config.

## Zero-real-PII guarantee

This document and the repository contain **no raw municipal or federal records
and no real personal data**. The committed fixtures under `tests/fixtures/` are
100% synthetic: fabricated addresses (`123 FAKE ST`), postal codes (`X0X 0X0`),
names, permit identifiers, and Lake Ontario coordinates. This document contains
only public licence terms and source metadata.

The production PII redaction wall is a Phase 5 target. The no-real-PII-in-Git
rule applies now and is enforced by `.gitignore` and
[`tests/ingest/test_offline_fixtures.py`](../tests/ingest/test_offline_fixtures.py).

## Federal sources

Statistics Canada publishes both federal datasets under the Open Government
Licence – Canada.

### statcan_odb_v3_on

- **Dataset:** Open Database of Buildings (ODB v3.0 — Ontario)
- **Provider:** Statistics Canada
- **Jurisdiction:** Canada (Ontario)
- **Catalogue / version:** `34-26-0001` / `3.0`
- **Landing page:** <https://www150.statcan.gc.ca/n1/pub/34-26-0001/342600012018001-eng.htm>
- **License ID:** `ogl-canada`
- **License name:** Open Government Licence – Canada
- **License URL:** <https://open.canada.ca/en/open-government-licence-canada>
- `attribution_required`: `true`
- `indicate_changes_required`: `false`

**Required attribution text**

> Contains information licensed under the Open Government Licence – Canada.

**Suggested citation:** Statistics Canada. (2025). Open Database of Buildings
(Version 3.0). https://www150.statcan.gc.ca/n1/pub/34-26-0001/342600012018001-eng.htm

**Terms summary:** OGL-Canada grants a worldwide, royalty-free, perpetual,
non-exclusive licence for any lawful purpose, including commercial use and
adaptation. It requires attribution and, where possible, a link to the licence,
and it prohibits misrepresenting the data or implying endorsement. It excludes
personal information, third-party rights, and official marks or symbols. Consult
the linked licence text for the full terms.

### statcan_oda_v1_on

- **Dataset:** Open Database of Addresses (ODA v1.0 — Ontario)
- **Provider:** Statistics Canada
- **Jurisdiction:** Canada (Ontario)
- **Catalogue / version:** `46-26-0001` / `1.0`
- **Landing page:** <https://www.statcan.gc.ca/en/lode/databases/oda>
- **License ID:** `ogl-canada`
- **License name:** Open Government Licence – Canada
- **License URL:** <https://open.canada.ca/en/open-government-licence-canada>
- `attribution_required`: `true`
- `indicate_changes_required`: `false`

**Required attribution text**

> Contains information licensed under the Open Government Licence – Canada.

**Suggested citation:** Statistics Canada. (2021). Open Database of Addresses
(Version 1.0). https://www.statcan.gc.ca/en/lode/databases/oda

**Terms summary:** OGL-Canada grants a worldwide, royalty-free, perpetual,
non-exclusive licence for any lawful purpose, including commercial use and
adaptation. It requires attribution and, where possible, a link to the licence,
and it prohibits misrepresenting the data or implying endorsement. It excludes
personal information, third-party rights, and official marks or symbols. Consult
the linked licence text for the full terms.

## Municipal sources

Each municipal feed has its own licence and attribution obligation. The exact
strings below must be used verbatim in downstream outputs.

### toronto_building_permits

- **Dataset:** Building Permits (Active and Cleared)
- **Provider:** City of Toronto
- **Jurisdiction:** Toronto (`csduid` `3520005`)
- **License ID:** `ogl-toronto`
- **License name:** Open Government Licence – Toronto
- **License URL:** <https://open.toronto.ca/open-data-licence/>
- `attribution_required`: `true`
- `indicate_changes_required`: `false`

**Required attribution text**

> Contains information licensed under the Open Government Licence – Toronto.

**Terms summary:** The Open Government Licence – Toronto permits copying,
modification, publication, adaptation, and distribution for any lawful purpose.
Attribution is required, with a link where possible. Rights terminate
automatically on non-compliance. The licence excludes personal information,
records exempt under Ontario MFIPPA or PHIPA 2004, third-party rights, official
crests and logos, and patents or trademarks.

### brampton_building_permits

- **Dataset:** Building Permits
- **Provider:** City of Brampton
- **Jurisdiction:** Brampton (`csduid` `3521010`)
- **License ID:** `cc-by-4.0`
- **License name:** Creative Commons Attribution 4.0 International (CC BY 4.0)
- **License URL:** <https://creativecommons.org/licenses/by/4.0/>
- `attribution_required`: `true`
- `indicate_changes_required`: `true`

**Required attribution text**

> Contains information provided by the City of Brampton under CC BY 4.0 (modified/normalized from original source).

**Terms summary:** CC BY 4.0 is irrevocable and permits sharing and adaptation,
including commercially. It requires attribution, a link to the licence, an
indication of changes made, and no additional legal or technological
restrictions. It includes a privacy, publicity, and moral-rights notice.

### kitchener_building_permits

- **Dataset:** Building Permits
- **Provider:** The Corporation of the City of Kitchener
- **Jurisdiction:** Kitchener (`csduid` `3530013`)
- **License ID:** `ogl-kitchener-1.0`
- **License name:** Open Government Licence – The Corporation of the City of Kitchener v1.0
- **License URL:** <https://www.kitchener.ca/council-and-city-administration/data-and-maps/open-data-licence/>
- `attribution_required`: `false`
- `indicate_changes_required`: `false`

**Recorded attribution text (optional)**

> Contains information licensed under the Open Government Licence - The Corporation of the City of Kitchener.

**Terms summary:** The Kitchener licence is worldwide, royalty-free, perpetual,
and non-exclusive, and permits commercial use. Attribution is optional. It
excludes personal information and records not accessible under MFIPPA,
third-party rights, crests and logos, and intellectual property or trademarks.
The licence version in force at the access date governs.

## Downstream usage

`dim_data_sources` carries `license_id`, `license_name`, `license_url`,
`attribution_text`, `attribution_required`, and `indicate_changes_required` for
every source. Marts, maps, BI dashboards, and exports should read those fields
instead of hardcoding attribution strings.

- Toronto requires the attribution text and a link where possible.
- Brampton requires the attribution text, a licence link, and an indication
  that the data was modified or normalized.
- Kitchener records an optional attribution text; using it is recommended for
  consistency.
- Federal ODB and ODA require the OGL-Canada attribution text.

Outputs that combine real public records with synthetic `property_transactions`
must preserve `_data_origin` separation and must not imply endorsement by
Statistics Canada, the City of Toronto, the City of Brampton, or The Corporation
of the City of Kitchener.

## Verification

Run the offline sync test from the repository root:

```bash
pytest tests/docs/test_attribution_sync.py
```

The test loops over `project_dim_data_sources(load_ingestion_config())`, checks
that every source section carries the config's licence fields, attribution
text, and legal flags, and verifies that `README.md` and this document contain
no broken relative links.

External licence and landing-page URLs are checked manually on the host before
merge. CI runs with `--network none` and does not make HTTP requests.

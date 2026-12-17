"""Offline fixture coverage, schema-shape, and synthetic-data checks."""

from __future__ import annotations

import copy
import csv
import json
import math
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from canadian_buildings.config import (
    PROPERTY_TRANSACTIONS_SOURCE_ID,
    fixture_path,
    fixture_paths,
    fixture_specs,
    fixtures_dir,
    load_ingestion_config,
    parse_use_fixtures,
    use_fixtures,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_ROOT = REPO_ROOT / "tests" / "fixtures"

LAT_MIN, LAT_MAX = 43.45, 43.55
LON_MIN, LON_MAX = -79.25, -79.15

ODA_COLUMNS = [
    "latitude",
    "longitude",
    "source_id",
    "id",
    "group_id",
    "street_no",
    "street",
    "str_name",
    "str_type",
    "str_dir",
    "unit",
    "city",
    "postal_code",
    "full_addr",
    "city_pcs",
    "str_name_pcs",
    "str_type_pcs",
    "str_dir_pcs",
    "csduid",
    "csdname",
    "pruid",
    "provider",
]

ODB_COLUMNS = [
    "fid",
    "id",
    "source_id",
    "source",
    "dataset",
    "csduid",
    "csdname",
    "prov_terr",
    "name",
    "type",
    "address",
    "year_built",
    "units",
    "floors",
    "sq_ft",
    "height",
]

TORONTO_COLUMNS = [
    "_id",
    "PERMIT_NUM",
    "REVISION_NUM",
    "PERMIT_TYPE",
    "STRUCTURE_TYPE",
    "WORK",
    "STREET_NUM",
    "STREET_NAME",
    "STREET_TYPE",
    "STREET_DIRECTION",
    "POSTAL",
    "GEO_ID",
    "WARD_GRID",
    "APPLICATION_DATE",
    "ISSUED_DATE",
    "COMPLETED_DATE",
    "STATUS",
    "DESCRIPTION",
    "CURRENT_USE",
    "PROPOSED_USE",
    "DWELLING_UNITS_CREATED",
    "DWELLING_UNITS_LOST",
    "EST_CONST_COST",
    "ASSEMBLY",
    "INSTITUTIONAL",
    "RESIDENTIAL",
    "BUSINESS_AND_PERSONAL_SERVICES",
    "MERCANTILE",
    "INDUSTRIAL",
    "INTERIOR_ALTERATIONS",
    "DEMOLITION",
    "BUILDER_NAME",
]

BRAMPTON_COLUMNS = [
    "OBJECTID",
    "GIS_ID",
    "ADDRESS",
    "FOLDERRSN",
    "PERMITNUMBER",
    "SUBDESC",
    "WORKDESC",
    "ISSUEDATE",
    "INDATE",
    "STATUSDESC",
    "PROCESSDATE",
    "BUILDER",
    "CONTRACTOR",
    "EXPIRYDATE",
    "GFA",
    "SECOND_UNIT",
    "BEDROOMS",
    "STOREYS",
    "DWELLINGS",
]

KITCHENER_COLUMNS = [
    "OBJECTID",
    "PARCELID",
    "PERMITNO",
    "FOLDERRSN",
    "PERMIT_TYPE",
    "PERMIT_TYPE_CODE",
    "ROLL_NO",
    "FOLDERNAME",
    "LEGAL_DESCRIPTION",
    "PERMIT_STATUS",
    "STATUS_CODE",
    "APPLICATION_DATE",
    "ISSUE_DATE",
    "FINAL_DATE",
    "EXPIRY_DATE",
    "ISSUE_YEAR",
    "ISSUED_BY",
    "SUB_WORK_TYPE",
    "WORK_TYPE",
    "WORK_CODE",
    "PERMIT_DESCRIPTION",
    "CONSTRUCTION_VALUE",
    "TOTAL_UNITS",
    "UNITS_CREATED",
    "UNITS_LOST",
    "UNITS_NET_CHANGE",
    "REAR_YARD_RQRD",
    "LEFT_SIDE_YARD_RQRD",
    "RIGHT_SIDE_YARD_RQRD",
    "SPECIAL_CONDITIONS",
    "OWNERS",
    "APPLICANT",
    "CONTRACTOR",
    "CONTRACTOR_CONTACT",
    "EXTRACTION_DATE",
    "PERMIT_FEE",
    "STATCANGROSSAREA_M2",
    "EXISTING_GFA_M2",
    "PROPOSED_GFA",
    "TOTAL_GFA_M2",
    "OCCUPANCY_PERMITTED_DT",
    "ROWHOUSE_UNITS_CREATED",
    "STOREYS_PROPOSED",
    "GFA_GROUPC_CONSTR_SQFT",
    "NEW_FLOOR_AREA_SQFT",
]

CORE_TRANSACTION_FIELDS = {
    "transaction_id",
    "odb_id",
    "owner_id",
    "status",
    "sale_price_cad",
    "grantors",
    "grantees",
    "encumbrances",
    "_data_origin",
    "_source_id",
    "_batch_id",
}

SYNTHETIC_MARKERS = ("FAKE", "SAMPLE", "EXAMPLE", "PLACEHOLDER", "FICTIONAL")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
SYNTHETIC_EMAIL_RE = re.compile(r"[a-z][a-z0-9._-]*@example\.invalid")
PHONE_RE = re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b")
FULL_POSTAL_RE = re.compile(r"\b[A-Z]\d[A-Z]\s?\d[A-Z]\d\b", re.IGNORECASE)

_M_PER_DEG_LAT = 111_320.0
_M_PER_DEG_LON = _M_PER_DEG_LAT * math.cos(math.radians(43.5))


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames is not None
        return list(reader.fieldnames), list(reader)


def _read_geojson(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["type"] == "FeatureCollection"
    features = data["features"]
    assert isinstance(features, list)
    return features


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _iter_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)


def _geometry_points(geometry: dict[str, Any]) -> list[tuple[float, float]]:
    geometry_type = geometry["type"]
    coordinates = geometry["coordinates"]
    if geometry_type == "Point":
        return [(float(coordinates[0]), float(coordinates[1]))]
    if geometry_type == "Polygon":
        return [(float(lon), float(lat)) for lon, lat in coordinates[0]]
    raise AssertionError(f"unexpected fixture geometry type: {geometry_type}")


def _assert_in_lake_ontario_bbox(points: list[tuple[float, float]]) -> None:
    for lon, lat in points:
        assert LON_MIN <= lon <= LON_MAX, (lon, lat)
        assert LAT_MIN <= lat <= LAT_MAX, (lon, lat)


def _project(lon: float, lat: float) -> tuple[float, float]:
    return (lon * _M_PER_DEG_LON, lat * _M_PER_DEG_LAT)


def _point_in_ring(point: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    x, y = point
    inside = False
    j = len(ring) - 1
    for i, (xi, yi) in enumerate(ring):
        xj, yj = ring[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i
    return inside


def _distance_to_segment(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    px, py = point
    ax, ay = start
    bx, by = end
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _distance_to_ring(point: tuple[float, float], ring: list[tuple[float, float]]) -> float:
    return min(
        _distance_to_segment(point, ring[index], ring[(index + 1) % len(ring)])
        for index in range(len(ring))
    )


def _classify_point(
    point: tuple[float, float], polygons: list[list[tuple[float, float]]]
) -> tuple[str, float]:
    if any(_point_in_ring(point, polygon) for polygon in polygons):
        return "inside", 0.0
    distance = min(_distance_to_ring(point, polygon) for polygon in polygons)
    if distance <= 15:
        return "buffer", distance
    if distance > 50:
        return "greenfield", distance
    return "other", distance


def _polygon_from_feature(feature: dict[str, Any]) -> list[tuple[float, float]]:
    geometry = feature["geometry"]
    assert geometry["type"] == "Polygon"
    return [_project(float(lon), float(lat)) for lon, lat in geometry["coordinates"][0]]


def _synthetic(value: str | None) -> bool:
    if value is None or value in {"", ".."}:
        return True
    return any(marker in value.upper() for marker in SYNTHETIC_MARKERS)


def _assert_synthetic_postal_codes(value: str) -> None:
    for match in FULL_POSTAL_RE.finditer(value):
        assert match.group(0).upper() == "X0X 0X0", value


def test_postal_guard_rejects_lowercase_real_postal_code() -> None:
    with pytest.raises(AssertionError):
        _assert_synthetic_postal_codes("m5v 2t6")


def test_postal_guard_rejects_second_real_postal_code() -> None:
    with pytest.raises(AssertionError):
        _assert_synthetic_postal_codes("X0X 0X0 M5V 2T6")


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "t", "yes", "y", "on"])
def test_parse_use_fixtures_accepts_truthy(value: str) -> None:
    assert parse_use_fixtures(value) is True


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "f", "no", "n", "off"])
def test_parse_use_fixtures_accepts_falsy(value: str) -> None:
    assert parse_use_fixtures(value) is False


def test_parse_use_fixtures_unset_is_false() -> None:
    assert parse_use_fixtures(None) is False


@pytest.mark.parametrize("value", ["", " ", "maybe", "2", "truthy"])
def test_parse_use_fixtures_rejects_invalid(value: str) -> None:
    with pytest.raises(ValueError, match="USE_FIXTURES"):
        parse_use_fixtures(value)


def test_use_fixtures_reads_environment_mapping() -> None:
    assert use_fixtures({"USE_FIXTURES": "true"}) is True
    assert use_fixtures({"USE_FIXTURES": "false"}) is False
    assert use_fixtures({}) is False


def test_use_fixtures_reads_process_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("USE_FIXTURES", "true")
    assert use_fixtures() is True
    monkeypatch.setenv("USE_FIXTURES", "false")
    assert use_fixtures() is False
    monkeypatch.delenv("USE_FIXTURES", raising=False)
    assert use_fixtures() is False


def test_fixtures_dir_supports_override(tmp_path: Path) -> None:
    assert fixtures_dir() == FIXTURES_ROOT
    assert fixtures_dir(tmp_path) == tmp_path.resolve()


def test_fixture_specs_and_paths_honor_fixtures_root(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    specs = fixture_specs(fixtures_root=tmp_path)
    assert all(spec.path.is_relative_to(root) for spec in specs)
    assert fixture_path("statcan_oda_v1_on", fixtures_root=tmp_path).is_relative_to(root)
    assert fixture_paths(fixtures_root=tmp_path)["statcan_oda_v1_on"].is_relative_to(root)


def test_fixture_specs_cover_every_enabled_source() -> None:
    config = load_ingestion_config()
    specs = fixture_specs(config)
    expected = [
        *(source.source_id for source in config.federal_sources),
        *(city.source_id for city in config.cities if city.enabled),
        PROPERTY_TRANSACTIONS_SOURCE_ID,
    ]

    assert [spec.source_id for spec in specs] == expected
    assert len({spec.source_id for spec in specs}) == len(specs)

    federal_by_id = {source.source_id: source for source in config.federal_sources}
    city_by_id = {city.source_id: city for city in config.cities}

    for spec in specs:
        assert spec.path.is_file(), spec.path
        assert spec.path.is_relative_to(FIXTURES_ROOT)
        assert spec.path.suffix == f".{spec.file_format}"

        if spec.source_id in federal_by_id:
            source = federal_by_id[spec.source_id]
            assert spec.adapter_type == source.adapter_type
            assert spec.archive_format == source.archive_format
            assert spec.city_slug is None
            assert spec.csduid is None
        elif spec.source_id in city_by_id:
            city = city_by_id[spec.source_id]
            assert spec.city_slug == city.city_slug
            assert spec.csduid == city.csduid
            assert spec.adapter_type == city.adapter_type
            assert spec.archive_format is None
        else:
            assert spec.source_id == PROPERTY_TRANSACTIONS_SOURCE_ID
            assert spec.file_format == "jsonl"
            assert spec.city_slug is None
            assert spec.csduid is None
            assert spec.adapter_type is None


def test_fixture_specs_exclude_disabled_cities() -> None:
    config = copy.deepcopy(load_ingestion_config())
    disabled = config.cities[0]
    disabled.enabled = False

    specs = fixture_specs(config)
    assert disabled.source_id not in {spec.source_id for spec in specs}


def test_fixture_paths_and_lookup() -> None:
    paths = fixture_paths()
    assert paths[PROPERTY_TRANSACTIONS_SOURCE_ID] == (
        FIXTURES_ROOT / "transactions" / "property_transactions.jsonl"
    )
    assert fixture_path("statcan_oda_v1_on") == paths["statcan_oda_v1_on"]
    with pytest.raises(KeyError, match="missing"):
        fixture_path("missing")


def test_fixture_files_are_registered_and_named_canonically() -> None:
    specs = fixture_specs()
    registered = {spec.path.resolve() for spec in specs}
    categories = {"statcan", "municipal", "transactions"}
    discovered = {
        path.resolve()
        for category in categories
        for path in (FIXTURES_ROOT / category).iterdir()
        if path.suffix in {".csv", ".geojson", ".jsonl"}
    }

    assert discovered == registered
    for spec in specs:
        assert spec.path.parent.name in categories
        assert spec.path.name == f"{spec.source_id}{spec.path.suffix}"


def test_oda_fixture_has_raw_columns_and_lake_ontario_points() -> None:
    columns, rows = _read_csv(fixture_path("statcan_oda_v1_on"))
    assert columns == ODA_COLUMNS
    assert 3 <= len(rows) <= 5
    for row in rows:
        _assert_in_lake_ontario_bbox([(float(row["longitude"]), float(row["latitude"]))])


def test_odb_fixture_has_raw_columns_and_polygons() -> None:
    features = _read_geojson(fixture_path("statcan_odb_v3_on"))
    assert 3 <= len(features) <= 5
    for feature in features:
        assert set(feature["properties"]) == set(ODB_COLUMNS)
        assert feature["geometry"]["type"] == "Polygon"
        _assert_in_lake_ontario_bbox(_geometry_points(feature["geometry"]))


@pytest.mark.parametrize(
    ("source_id", "columns", "geometry_type"),
    [
        ("toronto_building_permits", TORONTO_COLUMNS, None),
        ("brampton_building_permits", BRAMPTON_COLUMNS, "Point"),
        ("kitchener_building_permits", KITCHENER_COLUMNS, "Point"),
    ],
)
def test_municipal_fixture_matches_raw_columns(
    source_id: str, columns: list[str], geometry_type: str | None
) -> None:
    path = fixture_path(source_id)
    if geometry_type is None:
        header, rows = _read_csv(path)
        assert header == columns
        assert 3 <= len(rows) <= 5
        return

    features = _read_geojson(path)
    assert 3 <= len(features) <= 5
    for feature in features:
        assert set(feature["properties"]) == set(columns)
        assert feature["geometry"]["type"] == geometry_type
        _assert_in_lake_ontario_bbox(_geometry_points(feature["geometry"]))


def test_oda_points_cover_inside_buffer_and_greenfield() -> None:
    odb_features = _read_geojson(fixture_path("statcan_odb_v3_on"))
    polygons = [_polygon_from_feature(feature) for feature in odb_features]
    _, oda_rows = _read_csv(fixture_path("statcan_oda_v1_on"))

    classes = [
        _classify_point(
            _project(float(row["longitude"]), float(row["latitude"])),
            polygons,
        )
        for row in oda_rows
    ]
    labels = [label for label, _ in classes]
    assert "inside" in labels
    assert "buffer" in labels
    assert "greenfield" in labels
    assert "other" not in labels
    assert all(5 <= distance <= 15 for label, distance in classes if label == "buffer")


@pytest.mark.parametrize(
    ("source_id", "csduid"),
    [
        ("brampton_building_permits", "3521010"),
        ("kitchener_building_permits", "3530013"),
    ],
)
def test_native_points_cover_inside_buffer_and_greenfield(source_id: str, csduid: str) -> None:
    odb_features = _read_geojson(fixture_path("statcan_odb_v3_on"))
    polygon_by_csduid = {
        feature["properties"]["csduid"]: _polygon_from_feature(feature) for feature in odb_features
    }
    polygon = polygon_by_csduid[csduid]

    features = _read_geojson(fixture_path(source_id))
    classes = [
        _classify_point(
            _project(*_geometry_points(feature["geometry"])[0]),
            [polygon],
        )
        for feature in features
    ]
    labels = [label for label, _ in classes]
    assert "inside" in labels
    assert "buffer" in labels
    assert "greenfield" in labels
    assert "other" not in labels
    assert all(5 <= distance <= 15 for label, distance in classes if label == "buffer")


def test_toronto_permit_address_matches_oda_join_key() -> None:
    toronto = next(city for city in load_ingestion_config().cities if city.city_slug == "toronto")
    _, permits = _read_csv(fixture_path("toronto_building_permits"))
    _, addresses = _read_csv(fixture_path("statcan_oda_v1_on"))

    permit_keys = {
        (
            toronto.csduid,
            row["STREET_NUM"].strip().upper(),
            row["STREET_NAME"].strip().upper(),
            row["STREET_TYPE"].strip().upper(),
            row["STREET_DIRECTION"].strip().upper(),
        )
        for row in permits
    }
    oda_keys = {
        (
            row["csduid"],
            row["street_no"].strip().upper(),
            row["str_name"].strip().upper(),
            row["str_type"].strip().upper(),
            row["str_dir"].strip().upper(),
        )
        for row in addresses
    }
    assert permit_keys & oda_keys == {(toronto.csduid, "123", "FAKE", "ST", "")}


def test_track_a_fixtures_have_no_envelope_columns() -> None:
    for source_id in (
        "statcan_odb_v3_on",
        "statcan_oda_v1_on",
        "toronto_building_permits",
        "brampton_building_permits",
        "kitchener_building_permits",
    ):
        path = fixture_path(source_id)
        if path.suffix == ".csv":
            header, _ = _read_csv(path)
            for column in header:
                assert column == "_id" or not column.startswith("_"), column
        else:
            for feature in _read_geojson(path):
                for key in feature["properties"]:
                    assert not key.startswith("_"), key


def test_property_transactions_fixture_has_core_shape_and_envelope() -> None:
    records = _read_jsonl(fixture_path(PROPERTY_TRANSACTIONS_SOURCE_ID))
    assert 3 <= len(records) <= 5
    assert any(record["encumbrances"] for record in records)

    assert {record["status"] for record in records} == {
        "LISTED",
        "CONDITIONAL",
        "CLOSED",
        "REGISTERED",
    }
    assert len({record["transaction_id"] for record in records}) == len(records)
    batch_ids = {record["_batch_id"] for record in records}
    assert len(batch_ids) == 1
    assert all(batch_ids)

    for record in records:
        assert set(record) >= CORE_TRANSACTION_FIELDS
        assert "tx_id" not in record
        assert "state" not in record
        assert record["_data_origin"] == "synthetic"
        assert record["_source_id"] == "synthetic_fixture"
        assert record.get("_chaos_mode") is None
        assert record["owner_id"].startswith("owner-fixture-")
        assert re.fullmatch(r"[0-9a-f]{32}", record["odb_id"])
        for key in ("grantors", "grantees", "encumbrances"):
            assert isinstance(record[key], list)
        for party in record["grantors"]:
            assert set(party) == {"name", "ownership_pct"}
        for party in record["grantees"]:
            assert set(party) == {"name", "ownership_pct", "email"}


def test_transaction_odb_ids_reference_odb_fixture() -> None:
    odb_ids = {
        feature["properties"]["id"] for feature in _read_geojson(fixture_path("statcan_odb_v3_on"))
    }
    transaction_ids = {
        record["odb_id"] for record in _read_jsonl(fixture_path(PROPERTY_TRANSACTIONS_SOURCE_ID))
    }
    assert transaction_ids <= odb_ids


def test_fixtures_exercise_documented_edge_cases() -> None:
    _, toronto_rows = _read_csv(fixture_path("toronto_building_permits"))
    costs = {row["EST_CONST_COST"] for row in toronto_rows}
    assert "DO NOT UPDATE OR DELETE THIS INFO FIELD" in costs
    assert "50,000" in costs
    assert {len(row["POSTAL"]) for row in toronto_rows} == {3}
    assert "" in {row["STREET_DIRECTION"] for row in toronto_rows}
    assert "Plumbing(PS)" in {row["PERMIT_TYPE"] for row in toronto_rows}

    brampton = _read_geojson(fixture_path("brampton_building_permits"))
    assert any(
        isinstance(feature["properties"]["ISSUEDATE"], int)
        and feature["properties"]["ISSUEDATE"] > 10**12
        for feature in brampton
    )
    for feature in brampton:
        for field in ("GFA", "SECOND_UNIT", "BEDROOMS", "STOREYS", "DWELLINGS"):
            assert isinstance(feature["properties"][field], str)

    kitchener = _read_geojson(fixture_path("kitchener_building_permits"))
    assert "Permanent Sign Permits" in {
        feature["properties"]["PERMIT_TYPE"] for feature in kitchener
    }
    for feature in kitchener:
        for field in ("CONSTRUCTION_VALUE", "UNITS_NET_CHANGE", "PERMIT_FEE"):
            assert isinstance(feature["properties"][field], (int, float))
        for field in ("TOTAL_UNITS", "UNITS_CREATED", "UNITS_LOST"):
            assert isinstance(feature["properties"][field], str)

    odb = _read_geojson(fixture_path("statcan_odb_v3_on"))
    assert any(feature["properties"]["year_built"] == ".." for feature in odb)

    _, oda_rows = _read_csv(fixture_path("statcan_oda_v1_on"))
    assert any(not row["street_no"].isdigit() for row in oda_rows)
    assert any("," in row["full_addr"] for row in oda_rows)


def test_fixtures_contain_only_synthetic_pii_values() -> None:
    fixtures: list[Any] = [
        _read_csv(fixture_path("statcan_oda_v1_on"))[1],
        _read_geojson(fixture_path("statcan_odb_v3_on")),
        _read_csv(fixture_path("toronto_building_permits"))[1],
        _read_geojson(fixture_path("brampton_building_permits")),
        _read_geojson(fixture_path("kitchener_building_permits")),
        _read_jsonl(fixture_path(PROPERTY_TRANSACTIONS_SOURCE_ID)),
    ]

    for fixture in fixtures:
        for value in _iter_strings(fixture):
            for email in EMAIL_RE.findall(value):
                assert SYNTHETIC_EMAIL_RE.fullmatch(email), email
            assert not PHONE_RE.search(value), value
            _assert_synthetic_postal_codes(value)

    _, oda_rows = _read_csv(fixture_path("statcan_oda_v1_on"))
    for row in oda_rows:
        for field in ("street", "full_addr", "city", "provider"):
            assert _synthetic(row[field]), (field, row[field])
        assert row["postal_code"] in {"X0X 0X0", ""}

    for feature in _read_geojson(fixture_path("statcan_odb_v3_on")):
        properties = feature["properties"]
        for field in ("address", "source", "dataset", "name"):
            assert _synthetic(properties[field]), (field, properties[field])

    _, toronto_rows = _read_csv(fixture_path("toronto_building_permits"))
    for row in toronto_rows:
        for field in ("STREET_NAME", "DESCRIPTION", "BUILDER_NAME"):
            assert _synthetic(row[field]), (field, row[field])
        assert row["POSTAL"] in {"X0X", ""}
        assert row["STREET_NUM"] in {"123", "456", "789"}

    for feature in _read_geojson(fixture_path("brampton_building_permits")):
        properties = feature["properties"]
        for field in ("ADDRESS", "BUILDER", "CONTRACTOR"):
            assert _synthetic(properties[field]), (field, properties[field])

    for feature in _read_geojson(fixture_path("kitchener_building_permits")):
        properties = feature["properties"]
        for field in (
            "FOLDERNAME",
            "PERMIT_DESCRIPTION",
            "SPECIAL_CONDITIONS",
            "ISSUED_BY",
            "APPLICANT",
            "CONTRACTOR",
            "OWNERS",
            "CONTRACTOR_CONTACT",
            "LEGAL_DESCRIPTION",
        ):
            assert _synthetic(properties[field]), (field, properties[field])
        assert "XXX" in properties["ROLL_NO"]

    for record in _read_jsonl(fixture_path(PROPERTY_TRANSACTIONS_SOURCE_ID)):
        assert _synthetic(record["deed_covenants_or_notes"]), record["deed_covenants_or_notes"]
        assert record["owner_id"].startswith("owner-fixture-")
        for party in (*record["grantors"], *record["grantees"]):
            assert _synthetic(party["name"]), party["name"]
        for grantee in record["grantees"]:
            assert SYNTHETIC_EMAIL_RE.fullmatch(grantee["email"]), grantee["email"]
        for encumbrance in record["encumbrances"]:
            assert _synthetic(encumbrance["holder"]), encumbrance["holder"]

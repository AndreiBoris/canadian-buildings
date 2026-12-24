"""StatCan ODA/ODB source ingest adapters: filtering, provenance, and archive I/O."""

from __future__ import annotations

import copy
import csv
import io
import json
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import shapely
from shapely import wkt as shapely_wkt
from tests.ingest.fakes import FakeCatalog, FakeS3
from tests.ingest.statcan_archives import (
    ODB_ATTRIBUTE_COLUMNS,
    gpkg_blob,
    gpkg_bytes,
    oda_zip,
    odb_zip,
    wkb_rectangle,
    zip_bytes,
)

import canadian_buildings.ingest.registry as registry
from canadian_buildings.config import fixtures_dir, load_http_defaults, load_ingestion_config
from canadian_buildings.config.models import (
    CsvZipFederalSource,
    FederalSource,
    GpkgZipFederalSource,
)
from canadian_buildings.ingest import (
    INGEST_NAMESPACE,
    AdapterContext,
    HttpClient,
    LandingCache,
    build_builtin_adapters,
    build_raw_iceberg_destination,
    http_policy,
    registered_adapters,
    run_sources,
    sync_registry,
)
from canadian_buildings.ingest.cli import main
from canadian_buildings.ingest.errors import IngestConfigError, SourceFormatError
from canadian_buildings.ingest.statcan import TABLES, StatcanOdaAdapter, StatcanOdbAdapter
from canadian_buildings.ingest.statcan.common import (
    archive_member,
    configured_csduids,
    csduid_text,
)
from canadian_buildings.ingest.statcan.odb import read_geojson_rows, read_gpkg_rows
from canadian_buildings.lakehouse.settings import LakehouseSettings

FIXED_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
BATCH = "batch-fixed"
USER_AGENT = "canadian-buildings-statcan-test/1.0"
ODA_SOURCE_ID = "statcan_oda_v1_on"
ODB_SOURCE_ID = "statcan_odb_v3_on"
FIXTURES_ROOT = fixtures_dir()
ODB_TABLE = f"{INGEST_NAMESPACE}.statcan_odb_raw"
ODA_TABLE = f"{INGEST_NAMESPACE}.statcan_oda_raw"


def _federal_source(source_id: str) -> FederalSource:
    for source in load_ingestion_config().federal_sources:
        if source.source_id == source_id:
            return source
    raise AssertionError(f"missing federal source {source_id!r} in the ingestion config")


def _oda_source() -> CsvZipFederalSource:
    source = _federal_source(ODA_SOURCE_ID)
    assert isinstance(source, CsvZipFederalSource)
    return source


def _odb_source() -> GpkgZipFederalSource:
    source = _federal_source(ODB_SOURCE_ID)
    assert isinstance(source, GpkgZipFederalSource)
    return source


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep registration tests independent of session order and CLI leaks."""
    monkeypatch.setattr(registry, "_ADAPTERS", {})


def _csduids(config: Any | None = None) -> frozenset[str]:
    return configured_csduids(load_ingestion_config() if config is None else config)


def _context(
    adapter: StatcanOdaAdapter | StatcanOdbAdapter,
    *,
    offline: bool,
    fixtures_root: Path = FIXTURES_ROOT,
    landing: LandingCache | None = None,
) -> AdapterContext:
    return AdapterContext(
        spec=adapter.spec(),
        offline=offline,
        data_origin="synthetic" if offline else "real",
        batch_id=BATCH,
        ingested_at=FIXED_TIME,
        http=None,
        landing=landing,
        fixtures_root=fixtures_root,
    )


def _collect(
    adapter: StatcanOdaAdapter | StatcanOdbAdapter,
    context: AdapterContext,
) -> list[tuple[str, list[Mapping[str, Any]]]]:
    return [(batch.source_url, list(batch.rows)) for batch in adapter.batches(context)]


def _transport(payloads: dict[str, bytes]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = payloads.get(str(request.url))
        if payload is None:
            return httpx.Response(500)
        return httpx.Response(200, content=payload, headers={"ETag": '"v1"'})

    return httpx.MockTransport(handler)


def _destination_factory(catalog: FakeCatalog) -> Callable[..., Any]:
    return lambda settings, namespace: build_raw_iceberg_destination(
        settings,
        namespace,
        catalog_factory=cast(Any, lambda _: catalog),
    )


def _run(
    adapters: list[StatcanOdaAdapter | StatcanOdbAdapter],
    settings: LakehouseSettings,
    catalog: FakeCatalog,
    tmp_path: Path,
    *,
    mode: str,
    payloads: dict[str, bytes],
    s3: FakeS3,
) -> Any:
    def landing_factory(resolved: LakehouseSettings, *, http: HttpClient) -> LandingCache:
        return LandingCache(resolved, s3=s3, http=http, tmp_dir=tmp_path / "landing")

    return run_sources(
        adapters,
        config=load_ingestion_config(),
        settings=settings,
        mode=cast(Any, mode),
        pipelines_dir=tmp_path / "pipelines",
        environ={"APP_USER_AGENT": USER_AGENT, "XDG_CACHE_HOME": str(tmp_path)},
        destination_factory=_destination_factory(catalog),
        landing_factory=landing_factory,
        transport=_transport(payloads),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )


@pytest.fixture
def live_landing(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> Any:
    """Build real ``LandingCache`` instances and close their clients afterwards."""
    resources: list[tuple[LandingCache, HttpClient]] = []

    def build(
        payloads: dict[str, bytes], *, s3: FakeS3 | None = None
    ) -> tuple[LandingCache, FakeS3]:
        resolved_s3 = s3 if s3 is not None else FakeS3()
        http = HttpClient(
            http_policy(load_http_defaults(), {"APP_USER_AGENT": USER_AGENT}),
            transport=_transport(payloads),
            sleep=lambda _: None,
        )
        cache = LandingCache(settings, s3=resolved_s3, http=http, tmp_dir=tmp_path / "landing")
        resources.append((cache, http))
        return cache, resolved_s3

    yield build

    for cache, http in resources:
        cache.close()
        http.close()


def _odb_row(
    identifier: str,
    csduid: str,
    *,
    z: float = 0.0,
    geom_blob: bytes | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {column: ".." for column in ODB_ATTRIBUTE_COLUMNS}
    row.update(
        {
            "id": identifier,
            "source_id": f"FAKE-SOURCE-{identifier[-4:]}",
            "source": "Fake Municipality",
            "dataset": "Fake Building Footprints",
            "csduid": csduid,
            "csdname": "Fake CSD",
            "prov_terr": "ON",
        }
    )
    row["geom_blob"] = (
        geom_blob if geom_blob is not None else gpkg_blob(wkb_rectangle(0, 0, 1, 1, z=z))
    )
    return row


def _shard_payloads(
    source: FederalSource,
    rows_by_shard: list[list[dict[str, Any]]],
) -> dict[str, bytes]:
    return {
        url: odb_zip(rows) for url, rows in zip(source.download_urls, rows_by_shard, strict=True)
    }


# --- offline mode -----------------------------------------------------------------


def test_oda_offline_excludes_unconfigured_csduid(tmp_path: Path) -> None:
    source = _oda_source()
    fixture = FIXTURES_ROOT / "statcan" / "statcan_oda_v1_on.csv"
    with fixture.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        header = list(reader.fieldnames or [])
        rows = list(reader)
    out_of_scope = dict(rows[0], id="0" * 31 + "9", csduid="3599999")
    no_csduid = dict(rows[0], id="0" * 31 + "8", csduid="")
    expected_ids = {row["id"] for row in rows}
    target = tmp_path / "statcan" / fixture.name
    target.parent.mkdir()
    with target.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=header)
        writer.writeheader()
        writer.writerows([*rows, out_of_scope, no_csduid])

    adapter = StatcanOdaAdapter(source, _csduids())
    batches = _collect(adapter, _context(adapter, offline=True, fixtures_root=tmp_path))

    rows = batches[0][1]
    assert len(rows) == 3
    assert "3599999" not in {row["csduid"] for row in rows}
    assert {row["id"] for row in rows} == expected_ids


def test_oda_offline_excludes_disabled_city() -> None:
    config = copy.deepcopy(load_ingestion_config())
    brampton = next(city for city in config.cities if city.csduid == "3521010")
    brampton.enabled = False
    csduids = _csduids(config)
    assert csduids == frozenset({"3520005", "3530013"})

    adapter = StatcanOdaAdapter(_oda_source(), csduids)
    batches = _collect(adapter, _context(adapter, offline=True))

    rows = batches[0][1]
    assert len(rows) == 2
    assert "3521010" not in {row["csduid"] for row in rows}


def test_oda_offline_preserves_raw_columns_verbatim() -> None:
    fixture = FIXTURES_ROOT / "statcan" / "statcan_oda_v1_on.csv"
    with fixture.open(newline="", encoding="utf-8") as stream:
        header = list(csv.DictReader(stream).fieldnames or [])

    adapter = StatcanOdaAdapter(_oda_source(), _csduids())
    rows = _collect(adapter, _context(adapter, offline=True))[0][1]

    assert list(rows[0]) == header
    assert rows[0]["id"] == "0" * 31 + "1"
    assert rows[1]["street_no"] == "12A"
    assert "," in rows[1]["full_addr"]
    assert rows[0]["str_dir"] == ""
    assert all(not key.startswith("_") for row in rows for key in row)


def test_odb_offline_excludes_unconfigured_csduid(tmp_path: Path) -> None:
    source = _odb_source()
    fixture = FIXTURES_ROOT / "statcan" / "statcan_odb_v3_on.geojson"
    data = json.loads(fixture.read_text(encoding="utf-8"))
    extra = copy.deepcopy(data["features"][0])
    extra["properties"].update({"id": "f" * 32, "csduid": "3599999"})
    data["features"].append(extra)
    target = tmp_path / "statcan" / fixture.name
    target.parent.mkdir()
    target.write_text(json.dumps(data), encoding="utf-8")

    adapter = StatcanOdbAdapter(source, _csduids())
    rows = _collect(adapter, _context(adapter, offline=True, fixtures_root=tmp_path))[0][1]

    assert len(rows) == 3
    assert "3599999" not in {row["csduid"] for row in rows}


def test_odb_offline_serializes_multipolygon_z_wkt() -> None:
    adapter = StatcanOdbAdapter(_odb_source(), _csduids())
    rows = _collect(adapter, _context(adapter, offline=True))[0][1]

    assert len(rows) == 3
    for row in rows:
        assert row["geom_wkt"].startswith("MULTIPOLYGON Z")
        geometry = shapely_wkt.loads(row["geom_wkt"])
        assert geometry.geom_type == "MultiPolygon"
        assert geometry.has_z
        assert geometry.is_valid
        assert geometry.area > 0
        assert {
            coordinate[2] for coordinate in shapely.get_coordinates(geometry, include_z=True)
        } == {0.0}


def test_odb_offline_preserves_id_source_id_and_placeholders() -> None:
    adapter = StatcanOdbAdapter(_odb_source(), _csduids())
    rows = _collect(adapter, _context(adapter, offline=True))[0][1]

    assert list(rows[0]) == [*ODB_ATTRIBUTE_COLUMNS, "geom_wkt"]
    assert rows[0]["id"] == "0" * 31 + "1"
    assert rows[0]["source_id"] == "FAKE-SOURCE-0001"
    assert rows[0]["name"] == ".."
    assert rows[0]["year_built"] == ".."
    assert all(not key.startswith("_") for row in rows for key in row)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (3520005, "3520005"),
        (3520005.0, "3520005"),
        (3520005.5, None),
        (True, None),
        (None, None),
        (" 3520005 ", "3520005"),
        ("", None),
    ],
)
def test_csduid_text_normalizes_storage_variants(value: object, expected: str | None) -> None:
    assert csduid_text(value) == expected


def test_odb_offline_missing_csduid_fails_closed(tmp_path: Path) -> None:
    data = {
        "type": "FeatureCollection",
        "features": [
            {"type": "Feature", "properties": {"id": "a" * 32}, "geometry": None},
        ],
    }
    target = tmp_path / "statcan" / "statcan_odb_v3_on.geojson"
    target.parent.mkdir()
    target.write_text(json.dumps(data), encoding="utf-8")

    adapter = StatcanOdbAdapter(_odb_source(), _csduids())
    with pytest.raises(SourceFormatError, match="missing csduid"):
        _collect(adapter, _context(adapter, offline=True, fixtures_root=tmp_path))


def test_odb_offline_malformed_geometry_is_rejected(tmp_path: Path) -> None:
    data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"id": "a" * 32, "csduid": "3520005"},
                "geometry": "not-a-geometry",
            },
        ],
    }
    target = tmp_path / "statcan" / "statcan_odb_v3_on.geojson"
    target.parent.mkdir()
    target.write_text(json.dumps(data), encoding="utf-8")

    adapter = StatcanOdbAdapter(_odb_source(), _csduids())
    with pytest.raises(SourceFormatError, match="malformed geometry"):
        _collect(adapter, _context(adapter, offline=True, fixtures_root=tmp_path))


# --- live mode --------------------------------------------------------------------


def test_live_odb_yields_one_batch_per_shard_with_its_url(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    source = _odb_source()
    urls = list(source.download_urls)
    payloads = {
        urls[0]: odb_zip(
            [
                _odb_row("a" * 32, "3520005"),
                _odb_row("b" * 32, "3521010"),
                _odb_row("c" * 32, "3506008"),
            ]
        ),
        # A zero-match shard must still be fetched and skipped cleanly.
        urls[1]: odb_zip([_odb_row("d" * 32, "3506008")]),
        urls[2]: odb_zip([_odb_row("e" * 32, "3530013")]),
    }
    catalog = FakeCatalog()

    summary = _run(
        [StatcanOdbAdapter(source, _csduids())],
        settings,
        catalog,
        tmp_path,
        mode="live",
        payloads=payloads,
        s3=FakeS3(),
    )

    assert summary.results[0].status == "succeeded"
    assert summary.results[0].rows == 3
    assert [entry["url"] for entry in summary.results[0].landing] == urls
    appended = catalog.tables[ODB_TABLE].appended[0]
    assert appended.column("_source_url").to_pylist() == [urls[0], urls[0], urls[2]]
    assert set(appended.column("_city").to_pylist()) == {None}
    assert set(appended.column("_data_origin").to_pylist()) == {"real"}
    assert appended.column("id").to_pylist() == ["a" * 32, "b" * 32, "e" * 32]


def test_live_oda_reads_the_main_csv_and_ignores_the_sidecar(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _oda_source()
    first = "0" * 31 + "1"
    second = "0" * 31 + "2"
    csv_text = f"id,csduid,full_addr\n{first},3520005,1 FAKE ST\n{second},3506008,2 OTHER ST\n"
    cache, _ = live_landing({source.download_urls[0]: oda_zip(csv_text)})

    adapter = StatcanOdaAdapter(source, _csduids())
    batches = _collect(adapter, _context(adapter, offline=False, landing=cache))

    assert [url for url, _ in batches] == [source.download_urls[0]]
    assert [row["id"] for row in batches[0][1]] == [first]


def test_live_oda_handles_crlf_and_a_utf8_bom(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _oda_source()
    identifier = "0" * 31 + "1"
    csv_text = f'\ufeffid,csduid,full_addr\r\n{identifier},3520005,"FAKE, ST"\r\n'
    cache, _ = live_landing({source.download_urls[0]: oda_zip(csv_text)})

    adapter = StatcanOdaAdapter(source, _csduids())
    rows = _collect(adapter, _context(adapter, offline=False, landing=cache))[0][1]

    assert list(rows[0]) == ["id", "csduid", "full_addr"]
    assert rows[0]["id"] == identifier
    assert rows[0]["full_addr"] == "FAKE, ST"


def test_live_oda_end_to_end_sets_provenance_and_cleans_up(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    source = _oda_source()
    identifier = "0" * 31 + "1"
    payloads = {
        source.download_urls[0]: oda_zip(f"id,csduid,full_addr\n{identifier},3520005,1 FAKE ST\n")
    }
    catalog = FakeCatalog()

    summary = _run(
        [StatcanOdaAdapter(source, _csduids())],
        settings,
        catalog,
        tmp_path,
        mode="live",
        payloads=payloads,
        s3=FakeS3(),
    )

    assert summary.results[0].status == "succeeded"
    assert summary.results[0].rows == 1
    appended = catalog.tables[ODA_TABLE].appended[0]
    assert appended.column("_source_url").to_pylist() == [source.download_urls[0]]
    assert set(appended.column("_city").to_pylist()) == {None}
    assert set(appended.column("_data_origin").to_pylist()) == {"real"}
    assert list((tmp_path / "landing").iterdir()) == []


def test_oda_quoted_field_keeps_an_embedded_newline(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _oda_source()
    identifier = "0" * 31 + "1"
    csv_text = f'id,csduid,full_addr\n{identifier},3520005,"1 FAKE ST\nUNIT 2"\n'
    cache, _ = live_landing({source.download_urls[0]: oda_zip(csv_text)})

    adapter = StatcanOdaAdapter(source, _csduids())
    rows = _collect(adapter, _context(adapter, offline=False, landing=cache))[0][1]

    assert rows[0]["full_addr"] == "1 FAKE ST\nUNIT 2"


def test_oda_live_missing_csduid_column_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _oda_source()
    cache, _ = live_landing({source.download_urls[0]: oda_zip("id,full_addr\n1,FAKE ST\n")})

    adapter = StatcanOdaAdapter(source, _csduids())
    with pytest.raises(SourceFormatError, match="missing the csduid column"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))


def test_oda_empty_csv_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _oda_source()
    cache, _ = live_landing({source.download_urls[0]: oda_zip("")})

    adapter = StatcanOdaAdapter(source, _csduids())
    with pytest.raises(SourceFormatError, match="missing the csduid column"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))


def test_oda_invalid_utf8_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _oda_source()
    # oda_zip encodes str as UTF-8, so build the invalid byte payload directly.
    payload = b"id,csduid,full_addr\n" + b"0" * 31 + b"1,3520005,CAF\xe9 ST\n"
    cache, _ = live_landing({source.download_urls[0]: zip_bytes({"ODA_ON_v1.csv": payload})})

    adapter = StatcanOdaAdapter(source, _csduids())
    with pytest.raises(SourceFormatError, match="unreadable ODA CSV"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))


def test_odb_live_missing_csduid_column_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _odb_source()
    payload = odb_zip([{"id": "a" * 32}], columns=("id", "source_id"))
    cache, _ = live_landing(dict.fromkeys(source.download_urls, payload))

    adapter = StatcanOdbAdapter(source, _csduids())
    with pytest.raises(SourceFormatError, match="missing csduid"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))


def test_live_archives_spool_through_landing_cache_and_clean_up(
    settings: LakehouseSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gpkg_tmp = tmp_path / "gpkg-tmp"
    gpkg_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(gpkg_tmp))
    source = _odb_source()
    payloads = _shard_payloads(
        source,
        [[_odb_row("a" * 32, "3520005")], [], []],
    )
    s3 = FakeS3()

    summary = _run(
        [StatcanOdbAdapter(source, _csduids())],
        settings,
        FakeCatalog(),
        tmp_path,
        mode="live",
        payloads=payloads,
        s3=s3,
    )

    assert summary.results[0].status == "succeeded"
    assert all(bucket == settings.buckets.landing for bucket, _ in s3.objects)
    assert all(key.startswith(f"{ODB_SOURCE_ID}/") for _, key in s3.objects)
    assert sum(1 for _, key in s3.objects if key.endswith(".zip")) == 3
    assert list((tmp_path / "landing").iterdir()) == []
    assert list(gpkg_tmp.iterdir()) == []


def test_live_gpkg_geometry_preserves_z_ordinates(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _odb_source()
    payloads = _shard_payloads(
        source,
        [[_odb_row("a" * 32, "3520005", z=12.5)], [], []],
    )
    cache, _ = live_landing(payloads)

    adapter = StatcanOdbAdapter(source, _csduids())
    rows = _collect(adapter, _context(adapter, offline=False, landing=cache))[0][1]

    geometry = shapely_wkt.loads(rows[0]["geom_wkt"])
    assert shapely.get_coordinates(geometry, include_z=True)[0][2] == 12.5


def test_empty_gpkg_geometry_keeps_a_null_geom_wkt(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    source = _odb_source()
    empty_row = _odb_row("a" * 32, "3520005", geom_blob=gpkg_blob(b"", empty=True))
    payloads = _shard_payloads(
        source,
        [[empty_row, _odb_row("b" * 32, "3520005")], [], []],
    )
    catalog = FakeCatalog()

    summary = _run(
        [StatcanOdbAdapter(source, _csduids())],
        settings,
        catalog,
        tmp_path,
        mode="live",
        payloads=payloads,
        s3=FakeS3(),
    )

    assert summary.results[0].status == "succeeded"
    appended = catalog.tables[ODB_TABLE].appended[0]
    geom_wkt = appended.column("geom_wkt").to_pylist()
    assert geom_wkt[0] is None
    assert geom_wkt[1].startswith("MULTIPOLYGON Z")


def test_read_gpkg_rows_emits_none_for_all_empty_geometries(tmp_path: Path) -> None:
    # Direct reader check: write_rows only declares ENVELOPE_COLUMNS hints, so an
    # all-None geom_wkt load across every shard would fail loudly on pa.null().
    # Real StatCan ODB shards have zero empty geometries; add adapter-level column
    # hints only if #104 live data requires it.
    source = _odb_source()
    empty_row = _odb_row("a" * 32, "3520005", geom_blob=gpkg_blob(b"", empty=True))
    path = tmp_path / "all-empty.gpkg"
    path.write_bytes(gpkg_bytes([empty_row]))

    rows = list(read_gpkg_rows(path, source, _csduids()))

    assert len(rows) == 1
    assert rows[0]["geom_wkt"] is None


def test_read_gpkg_rows_returns_none_for_sql_null_geometry(tmp_path: Path) -> None:
    row = _odb_row("a" * 32, "3520005")
    row["geom_blob"] = None
    path = tmp_path / "null-geometry.gpkg"
    path.write_bytes(gpkg_bytes([row]))

    rows = list(read_gpkg_rows(path, _odb_source(), _csduids()))

    assert len(rows) == 1
    assert rows[0]["geom_wkt"] is None


def test_live_column_set_matches_the_offline_fixture(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _odb_source()
    payloads = _shard_payloads(source, [[_odb_row("a" * 32, "3520005")], [], []])
    cache, _ = live_landing(payloads)
    adapter = StatcanOdbAdapter(source, _csduids())

    live_rows = _collect(
        adapter,
        _context(adapter, offline=False, landing=cache),
    )[0][1]
    offline_rows = list(
        read_geojson_rows(
            FIXTURES_ROOT / "statcan" / "statcan_odb_v3_on.geojson",
            source,
            _csduids(),
        )
    )

    assert list(live_rows[0]) == list(offline_rows[0])


# --- fail-closed archive and format handling --------------------------------------


def test_archive_without_the_expected_member_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    live_landing: Any,
) -> None:
    gpkg_tmp = tmp_path / "gpkg-tmp"
    gpkg_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(gpkg_tmp))
    source = _odb_source()
    payload = zip_bytes({"readme.txt": b"not an archive"})
    cache, _ = live_landing(dict.fromkeys(source.download_urls, payload))
    adapter = StatcanOdbAdapter(source, _csduids())

    with pytest.raises(SourceFormatError, match=r"exactly one \.gpkg archive member"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))
    assert list(gpkg_tmp.iterdir()) == []


@pytest.mark.parametrize(
    "csv_text",
    [
        "id,csduid,full_addr\n" + "0" * 31 + "1,3520005\n",
        "id,csduid\n" + "0" * 31 + "1,3520005,extra\n",
    ],
)
def test_oda_row_with_wrong_field_count_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
    csv_text: str,
) -> None:
    source = _oda_source()
    cache, _ = live_landing({source.download_urls[0]: oda_zip(csv_text)})

    adapter = StatcanOdaAdapter(source, _csduids())
    with pytest.raises(SourceFormatError, match="wrong field count"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))


def test_live_odb_rejects_a_mismatched_crs(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _odb_source()
    payload = odb_zip([_odb_row("a" * 32, "3520005")], crs_id=4326)
    cache, _ = live_landing(dict.fromkeys(source.download_urls, payload))

    adapter = StatcanOdbAdapter(source, _csduids())
    with pytest.raises(SourceFormatError, match="expected EPSG:3347"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))


def test_live_odb_requires_exactly_one_feature_table(
    settings: LakehouseSettings,
    tmp_path: Path,
    live_landing: Any,
) -> None:
    source = _odb_source()
    payload = odb_zip([_odb_row("a" * 32, "3520005")], extra_feature_table=True)
    cache, _ = live_landing(dict.fromkeys(source.download_urls, payload))

    adapter = StatcanOdbAdapter(source, _csduids())
    with pytest.raises(SourceFormatError, match="exactly one feature table"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))


def test_archive_member_rejects_a_non_zip() -> None:
    with pytest.raises(SourceFormatError, match="unreadable zip archive"):
        archive_member(io.BytesIO(b"not a zip"), ".csv")


def test_archive_member_skips_macos_resource_entries() -> None:
    payload = zip_bytes(
        {
            "nested/__MACOSX/._ODA_ON_v1.csv": b"",
            "._ODA_ON_v1.csv": b"",
            "ODA_ON_v1.csv": b"id\n1\n",
        }
    )

    assert archive_member(io.BytesIO(payload), ".csv") == "ODA_ON_v1.csv"


def test_archive_member_rejects_multiple_candidates() -> None:
    payload = zip_bytes({"a.csv": b"", "b.csv": b""})

    with pytest.raises(SourceFormatError, match="found 2"):
        archive_member(io.BytesIO(payload), ".csv")


def test_corrupt_gpkg_cleans_up_its_temp_directory(
    settings: LakehouseSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    live_landing: Any,
) -> None:
    gpkg_tmp = tmp_path / "gpkg-tmp"
    gpkg_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(gpkg_tmp))
    source = _odb_source()
    payload = zip_bytes({"ODB_v3_ON_1.gpkg": b"not a sqlite database"})
    cache, _ = live_landing(dict.fromkeys(source.download_urls, payload))
    adapter = StatcanOdbAdapter(source, _csduids())

    with pytest.raises(SourceFormatError, match="unreadable GeoPackage database"):
        _collect(adapter, _context(adapter, offline=False, landing=cache))
    assert list(gpkg_tmp.iterdir()) == []


# --- registration and CLI ---------------------------------------------------------


def test_registry_covers_every_configured_federal_source() -> None:
    config = load_ingestion_config()

    sync_registry(build_builtin_adapters(config))
    sync_registry(build_builtin_adapters(config))

    federal_ids = {source.source_id for source in config.federal_sources}
    registered = {
        source_id: adapter
        for source_id, adapter in registered_adapters().items()
        if source_id in federal_ids
    }
    assert set(registered) == federal_ids
    for source in config.federal_sources:
        spec = registered[source.source_id].spec()
        assert spec.source_url == source.landing_url
        assert spec.table_name == TABLES[source.source_id]
        assert spec.city is None


def test_changed_federal_config_fails_closed() -> None:
    config = load_ingestion_config()
    sync_registry(build_builtin_adapters(config))
    before = registered_adapters()
    changed = copy.deepcopy(config)
    changed.federal_sources[0].version = "99.0"

    with pytest.raises(IngestConfigError, match="different configuration"):
        sync_registry(build_builtin_adapters(changed))

    assert registered_adapters() == before


def test_no_enabled_city_fails_closed() -> None:
    config = copy.deepcopy(load_ingestion_config())
    for city in config.cities:
        city.enabled = False

    with pytest.raises(IngestConfigError, match="at least one enabled city"):
        build_builtin_adapters(config)


def test_cli_list_sources_reports_both_statcan_tables(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(["--list-sources"], environ={}, adapters=None, config=None, settings=None)

    payload = json.loads(capsys.readouterr().out)
    sources = {source["source_id"]: source for source in payload["sources"]}
    assert exit_code == 0
    for source in load_ingestion_config().federal_sources:
        assert sources[source.source_id]["table"] == TABLES[source.source_id]
        assert sources[source.source_id]["source_url"] == source.landing_url


def test_cli_offline_runs_both_statcan_sources_end_to_end(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    catalog = FakeCatalog()

    exit_code = main(
        [
            "--offline",
            "--source",
            ODA_SOURCE_ID,
            "--source",
            ODB_SOURCE_ID,
            "--pipelines-dir",
            str(tmp_path / "state"),
        ],
        environ={"XDG_CACHE_HOME": str(tmp_path)},
        adapters=None,
        config=load_ingestion_config(),
        settings=settings,
        destination_factory=_destination_factory(catalog),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 0
    assert captured.err == ""
    assert {result["source_id"]: result["status"] for result in payload["results"]} == {
        ODA_SOURCE_ID: "succeeded",
        ODB_SOURCE_ID: "succeeded",
    }
    assert set(catalog.tables) == {ODA_TABLE, ODB_TABLE}
    for table_name in (ODA_TABLE, ODB_TABLE):
        table = catalog.tables[table_name]
        assert sum(appended.num_rows for appended in table.appended) == 3
        appended = table.appended[0]
        assert set(appended.column("_data_origin").to_pylist()) == {"synthetic"}
        assert set(appended.column("_city").to_pylist()) == {None}
    odb_columns = catalog.tables[ODB_TABLE].appended[0].column_names
    assert "geom_wkt" in odb_columns
    assert "odb_id" not in odb_columns


def test_one_shard_failure_is_isolated_from_the_other_source(
    settings: LakehouseSettings,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    oda_source = _oda_source()
    odb_source = _odb_source()
    urls = list(odb_source.download_urls)
    payloads = {
        oda_source.download_urls[0]: oda_zip(
            "id,csduid,full_addr\n" + "0" * 31 + "1,3520005,1 FAKE ST\n"
        ),
        urls[0]: odb_zip([_odb_row("a" * 32, "3520005")]),
        urls[2]: odb_zip([_odb_row("c" * 32, "3530013")]),
        # urls[1] is absent, so the transport answers 500 and exhausts retries.
    }
    catalog = FakeCatalog()
    s3 = FakeS3()
    secret = settings.landing_rw.secret_access_key.get_secret_value()

    exit_code = main(
        [
            "--source",
            ODA_SOURCE_ID,
            "--source",
            ODB_SOURCE_ID,
            "--pipelines-dir",
            str(tmp_path / "state"),
        ],
        environ={
            "APP_USER_AGENT": USER_AGENT,
            "USE_FIXTURES": "false",
            "XDG_CACHE_HOME": str(tmp_path),
        },
        adapters=None,
        config=load_ingestion_config(),
        settings=settings,
        destination_factory=_destination_factory(catalog),
        landing_factory=lambda resolved, *, http: LandingCache(
            resolved, s3=s3, http=http, tmp_dir=tmp_path / "landing"
        ),
        transport=_transport(payloads),
        now=lambda: FIXED_TIME,
        batch_id_factory=lambda source_id: BATCH,
        sleep=lambda _: None,
    )

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    results = {result["source_id"]: result for result in payload["results"]}
    assert exit_code == 1
    assert results[ODA_SOURCE_ID]["status"] == "succeeded"
    assert results[ODB_SOURCE_ID]["status"] == "failed"
    assert "500 after 4 attempts" in results[ODB_SOURCE_ID]["error"]
    assert ODA_TABLE in catalog.tables
    assert ODB_TABLE not in catalog.tables
    assert secret not in captured.out
    assert secret not in captured.err

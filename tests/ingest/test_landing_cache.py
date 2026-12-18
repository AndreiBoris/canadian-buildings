"""Conditional ``landing/`` cache behaviour."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.ingest.fakes import FailingBody, FakeS3, FakeS3Error

from canadian_buildings.config import load_http_defaults
from canadian_buildings.ingest.errors import IngestConfigError, LandingCacheError, OfflineModeError
from canadian_buildings.ingest.http import HttpClient, http_policy
from canadian_buildings.ingest.landing import (
    LANDING_SCHEMA_VERSION,
    LandingCache,
    LandingObject,
    landing_prefix,
)
from canadian_buildings.lakehouse.settings import LakehouseSettings

URL = "https://example.invalid/data/archive.zip"
UPSTREAM_ETAG = '"upstream-v1"'
UPSTREAM_LAST_MODIFIED = "Wed, 01 Jan 2026 00:00:00 GMT"


def _http(handler: Callable[[httpx.Request], httpx.Response]) -> HttpClient:
    policy = http_policy(
        load_http_defaults(),
        {"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
    )
    return HttpClient(
        policy,
        transport=httpx.MockTransport(handler),
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )


def _ok(body: bytes = b"archive-bytes") -> httpx.Response:
    return httpx.Response(
        200,
        content=body,
        headers={"ETag": UPSTREAM_ETAG, "Last-Modified": UPSTREAM_LAST_MODIFIED},
    )


def _cache(
    settings: LakehouseSettings,
    tmp_path: Path,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    s3: FakeS3 | None = None,
    s3_factory: Callable[..., Any] | None = None,
) -> LandingCache:
    kwargs: dict[str, Any] = {}
    if s3 is not None:
        kwargs["s3"] = s3
    if s3_factory is not None:
        kwargs["s3_factory"] = s3_factory
    return LandingCache(
        settings,
        http=_http(handler),
        tmp_dir=tmp_path / "landing-tmp",
        **kwargs,
    )


def _manifest(fake: FakeS3, settings: LakehouseSettings, source_id: str) -> dict[str, Any]:
    key = f"{landing_prefix(source_id, URL)}manifest.json"
    return json.loads(fake.objects[(settings.buckets.landing, key)])


def test_200_uploads_archive_and_persists_upstream_validators(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _ok()

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        landing = cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert landing.cache_status == "refreshed"
    assert landing.size_bytes == len(b"archive-bytes")
    assert landing.object_key.startswith("toronto_building_permits/")
    assert landing.object_key.endswith("archive.zip")
    assert landing.upstream_etag == UPSTREAM_ETAG
    assert landing.upstream_last_modified == UPSTREAM_LAST_MODIFIED
    assert fake.objects[(settings.buckets.landing, landing.object_key)] == b"archive-bytes"

    manifest = _manifest(fake, settings, "toronto_building_permits")
    assert manifest["schema_version"] == LANDING_SCHEMA_VERSION
    assert manifest["upstream_etag"] == UPSTREAM_ETAG
    assert manifest["upstream_last_modified"] == UPSTREAM_LAST_MODIFIED
    assert manifest["sha256"]
    assert "s3-etag" not in json.dumps(manifest)
    assert requests[0].headers["User-Agent"] == "canadian-buildings-test/0.0.0"
    assert list((tmp_path / "landing-tmp").iterdir()) == []


def test_304_returns_cached_object_without_upload(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("If-None-Match") == UPSTREAM_ETAG:
            return httpx.Response(304)
        return _ok()

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        first = cache.fetch("toronto_building_permits", URL)
        uploads = len(fake.operations("put_object"))
        second = cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert first.cache_status == "refreshed"
    assert second.cache_status == "hit"
    assert second.object_key == first.object_key
    assert second.upstream_etag == UPSTREAM_ETAG
    assert len(fake.operations("put_object")) == uploads
    assert requests[1].headers["If-None-Match"] == UPSTREAM_ETAG
    assert requests[1].headers["If-Modified-Since"] == UPSTREAM_LAST_MODIFIED


def test_304_with_missing_object_refetches(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.headers.get("If-None-Match") == UPSTREAM_ETAG:
            return httpx.Response(304)
        return _ok(b"fresh-bytes")

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        first = cache.fetch("toronto_building_permits", URL)
        del fake.objects[(settings.buckets.landing, first.object_key)]
        second = cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert second.cache_status == "refreshed"
    assert len(requests) == 3
    assert fake.objects[(settings.buckets.landing, second.object_key)] == b"fresh-bytes"


def test_repeated_304_after_object_expiry_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        # First fetch succeeds; every later request is a broken unconditional 304.
        return _ok() if len(calls) == 1 else httpx.Response(304)

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        first = cache.fetch("toronto_building_permits", URL)
        del fake.objects[(settings.buckets.landing, first.object_key)]
        with pytest.raises(LandingCacheError, match="304"):
            cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert list((tmp_path / "landing-tmp").iterdir()) == []


def test_unexpected_304_without_a_manifest_fails_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    cache = _cache(
        settings,
        tmp_path,
        lambda request: httpx.Response(304),
        s3=FakeS3(),
    )
    try:
        with pytest.raises(LandingCacheError, match="304"):
            cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()


def test_landing_rw_role_is_requested(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    roles: list[str] = []

    def factory(role: str, resolved: LakehouseSettings) -> FakeS3:
        roles.append(role)
        assert resolved is settings
        return fake

    cache = _cache(settings, tmp_path, lambda request: _ok(), s3_factory=factory)
    try:
        cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert roles == ["landing_rw"]
    assert fake.closed is True


def test_injected_client_is_not_closed(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    cache = _cache(settings, tmp_path, lambda request: _ok(), s3=fake)

    cache.close()

    assert fake.closed is False


@pytest.mark.parametrize(
    "payload",
    [
        b"{not json",
        json.dumps({"schema_version": 99, "url": URL}).encode("utf-8"),
        json.dumps(["not", "a", "mapping"]).encode("utf-8"),
    ],
)
def test_unusable_manifest_degrades_to_cache_miss(
    settings: LakehouseSettings,
    tmp_path: Path,
    payload: bytes,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    manifest_key = f"{landing_prefix('toronto_building_permits', URL)}manifest.json"
    fake.objects[(settings.buckets.landing, manifest_key)] = payload
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _ok()

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        landing = cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert landing.cache_status == "refreshed"
    assert "If-None-Match" not in requests[0].headers


def test_open_spools_a_seekable_zip_and_cleans_up(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("ODA_ON_v1.csv", "a,b\n1,2\n")
    payload = buffer.getvalue()
    fake = FakeS3()
    cache = _cache(settings, tmp_path, lambda request: _ok(payload), s3=fake)
    try:
        landing = cache.fetch("statcan_oda_v1_on", URL)
        with cache.open(landing) as handle:
            assert handle.seekable()
            with zipfile.ZipFile(handle) as archive:
                assert archive.namelist() == ["ODA_ON_v1.csv"]
    finally:
        cache.close()

    assert list((tmp_path / "landing-tmp").iterdir()) == []


def test_s3_errors_are_redacted(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    secret = settings.landing_rw.secret_access_key.get_secret_value()
    fake = FakeS3()
    fake.failures["put_object"] = RuntimeError(f"garage rejected {secret}")

    cache = _cache(settings, tmp_path, lambda request: _ok(), s3=fake)
    try:
        with pytest.raises(LandingCacheError) as exc_info:
            cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    message = str(exc_info.value)
    assert secret not in message
    assert "***" in message
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None


def test_missing_manifest_key_is_a_cache_miss(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    fake.failures["get_object"] = FakeS3Error("NoSuchKey")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(304) if "If-None-Match" in request.headers else _ok()

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        landing = cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    # No manifest is a cache miss, not a failure.
    assert landing.cache_status == "refreshed"
    assert "If-None-Match" not in requests[0].headers


def test_head_object_404_after_304_refetches(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(304) if "If-None-Match" in request.headers else _ok()

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        cache.fetch("toronto_building_permits", URL)
        fake.failures["head_object"] = FakeS3Error("404")
        refreshed = cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert fake.operations("head_object"), "head_object must be consulted after a 304"
    assert refreshed.cache_status == "refreshed"
    assert len(requests) == 3


def test_open_read_failure_is_redacted(
    settings: LakehouseSettings,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    (tmp_path / "landing-tmp").mkdir()
    secret = settings.landing_rw.secret_access_key.get_secret_value()
    fake = FakeS3()
    cache = _cache(settings, tmp_path, lambda request: _ok(), s3=fake)
    caplog.set_level(logging.DEBUG)
    try:
        landing = cache.fetch("toronto_building_permits", URL)
        fake.bodies[(settings.buckets.landing, landing.object_key)] = FailingBody(
            RuntimeError(f"stream broke for {secret}")
        )
        with pytest.raises(LandingCacheError) as exc_info, cache.open(landing):
            pass
    finally:
        cache.close()

    message = str(exc_info.value)
    assert secret not in message
    assert "***" in message
    assert exc_info.value.__cause__ is None
    assert exc_info.value.__context__ is None
    assert secret not in caplog.text
    assert list((tmp_path / "landing-tmp").iterdir()) == []


def test_query_string_is_stripped_from_errors_and_summary(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    token_url = f"{URL}?token=super-secret-token"

    summary = LandingObject(
        source_id="toronto_building_permits",
        url=token_url,
        bucket="landing",
        object_key="toronto_building_permits/x/archive.zip",
        manifest_key="toronto_building_permits/x/manifest.json",
        cache_status="hit",
        upstream_etag=None,
        upstream_last_modified=None,
        size_bytes=1,
    ).as_summary()
    assert summary["url"] == URL

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    cache = _cache(settings, tmp_path, handler, s3=FakeS3())
    try:
        with pytest.raises(LandingCacheError) as exc_info:
            cache.fetch("toronto_building_permits", token_url)
    finally:
        cache.close()

    message = str(exc_info.value)
    assert "super-secret-token" not in message
    assert "token=" not in message

    fake = FakeS3()
    calls: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(304) if "If-None-Match" in request.headers else _ok()

    cache = _cache(settings, tmp_path, ok_handler, s3=fake)
    try:
        first = cache.fetch("toronto_building_permits", token_url)
        second = cache.fetch("toronto_building_permits", token_url)
    finally:
        cache.close()

    assert first.cache_status == "refreshed"
    assert second.cache_status == "hit"
    manifest_key = f"{landing_prefix('toronto_building_permits', token_url)}manifest.json"
    manifest_text = fake.objects[(settings.buckets.landing, manifest_key)].decode("utf-8")
    manifest = json.loads(manifest_text)
    assert "super-secret-token" not in manifest_text
    assert "token=" not in manifest_text
    assert manifest["url"] == URL
    assert manifest["url_sha256"] == hashlib.sha256(token_url.encode("utf-8")).hexdigest()


def test_204_no_content_is_rejected_without_overwriting(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _ok() if len(calls) == 1 else httpx.Response(204)

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        first = cache.fetch("toronto_building_permits", URL)
        with pytest.raises(LandingCacheError, match="204"):
            cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert fake.objects[(settings.buckets.landing, first.object_key)] == b"archive-bytes"


def test_no_such_bucket_fails_fast_without_downloading(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    fake.failures["get_object"] = FakeS3Error("NoSuchBucket")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _ok()

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        with pytest.raises(LandingCacheError):
            cache.fetch("toronto_building_permits", URL)
    finally:
        cache.close()

    assert requests == []


def test_offline_fetch_raises_before_network(
    settings: LakehouseSettings,
    tmp_path: Path,
) -> None:
    (tmp_path / "landing-tmp").mkdir()
    fake = FakeS3()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _ok()

    cache = _cache(settings, tmp_path, handler, s3=fake)
    try:
        with pytest.raises(OfflineModeError):
            cache.fetch("toronto_building_permits", URL, offline=True)
    finally:
        cache.close()

    assert calls == []
    assert fake.calls == []


def test_keys_are_scoped_per_source_and_url() -> None:
    first = landing_prefix("toronto_building_permits", URL)
    second = landing_prefix("toronto_building_permits", f"{URL}?feed=cleared")
    other_source = landing_prefix("brampton_building_permits", URL)

    assert first.startswith("toronto_building_permits/")
    assert second.startswith("toronto_building_permits/")
    assert first != second
    assert other_source.startswith("brampton_building_permits/")
    assert ".." not in first + second + other_source


def test_cache_requires_an_http_client(settings: LakehouseSettings) -> None:
    with pytest.raises(IngestConfigError, match="HttpClient"):
        LandingCache(settings)

"""Conditional bulk-archive downloader and ``landing/`` cache.

Upstream validators live in a sidecar ``manifest.json`` object, never in the
S3 object's own ``ETag``: Garage's ``ETag`` identifies the stored object, while
``If-None-Match`` must echo the provider's validator. Nothing here ever hands a
``landing/`` key to the Iceberg writer, and the bucket has a 30-day TTL, so
landing paths must never appear in table metadata.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
import tempfile
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Final, Literal, TypeVar
from urllib.parse import urlsplit

import httpx

from canadian_buildings.lakehouse.clients import get_s3_client
from canadian_buildings.lakehouse.redaction import redact_secrets
from canadian_buildings.lakehouse.settings import LakehouseSettings, S3Role

from .errors import IngestConfigError, LandingCacheError, OfflineModeError
from .http import HttpClient, safe_url

LANDING_SCHEMA_VERSION: Final = 1
_MISSING_CODES: Final = frozenset({"404", "NoSuchKey", "NotFound"})
_UNSAFE_NAME: Final = re.compile(r"[^A-Za-z0-9._-]+")
_CHUNK_SIZE: Final = 1024 * 1024

T = TypeVar("T")

type CacheStatus = Literal["hit", "refreshed"]


@dataclass(frozen=True)
class LandingObject:
    """One cached upstream archive and the validators that produced it."""

    source_id: str
    url: str
    bucket: str
    object_key: str
    manifest_key: str
    cache_status: CacheStatus
    upstream_etag: str | None
    upstream_last_modified: str | None
    size_bytes: int

    def as_summary(self) -> dict[str, Any]:
        """Return the credential-free summary recorded in a run result."""
        return {
            "url": safe_url(self.url),
            "cache_status": self.cache_status,
            "size_bytes": self.size_bytes,
        }


def _archive_name(url: str) -> str:
    candidate = urlsplit(url).path.rsplit("/", 1)[-1]
    cleaned = _UNSAFE_NAME.sub("_", candidate).strip("._")
    return cleaned or "archive.bin"


def landing_prefix(source_id: str, url: str) -> str:
    """Return the per-source, per-URL key prefix inside the landing bucket."""
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return f"{source_id}/{digest}/"


def _missing(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if isinstance(response, Mapping):
        error = response.get("Error")
        if isinstance(error, Mapping):
            code = error.get("Code")
            if code is not None and str(code) in _MISSING_CODES:
                return True
    return False


def _sha256(handle: IO[bytes]) -> str:
    digest = hashlib.sha256()
    handle.seek(0)
    while chunk := handle.read(_CHUNK_SIZE):
        digest.update(chunk)
    handle.seek(0)
    return digest.hexdigest()


class LandingCache:
    """Download once, then reuse the ``landing/`` object until it changes.

    The cache owns its S3 client only when it constructs one; an injected client
    is left open for the caller. ``fetches()`` records only this instance's
    downloads so a run summary can attribute landing work to one source.
    """

    def __init__(
        self,
        settings: LakehouseSettings,
        *,
        s3: Any | None = None,
        s3_factory: Callable[[S3Role, LakehouseSettings], Any] = get_s3_client,
        http: HttpClient | None = None,
        tmp_dir: Path | None = None,
    ) -> None:
        if http is None:
            raise IngestConfigError("LandingCache requires an HttpClient")
        self._settings = settings
        self._http = http
        self._tmp_dir = Path(tmp_dir) if tmp_dir is not None else None
        self._bucket = settings.buckets.landing
        if s3 is None:
            self._s3 = s3_factory("landing_rw", settings)
            self._owns_s3 = True
        else:
            self._s3 = s3
            self._owns_s3 = False
        self._fetches: list[LandingObject] = []

    def fetches(self) -> tuple[LandingObject, ...]:
        """Return the archives this instance fetched or reused, in order."""
        return tuple(self._fetches)

    def fetch(
        self,
        source_id: str,
        url: str,
        *,
        offline: bool = False,
    ) -> LandingObject:
        """Return the cached archive, refreshing it only when upstream changed.

        ``304 Not Modified`` reuses the stored object. If the object expired
        under the landing TTL, one unconditional request refreshes it.
        """
        if offline:
            raise OfflineModeError(f"offline run cannot fetch {safe_url(url)}")

        prefix = landing_prefix(source_id, url)
        object_key = f"{prefix}{_archive_name(url)}"
        manifest_key = f"{prefix}manifest.json"
        url_sha256 = hashlib.sha256(url.encode("utf-8")).hexdigest()
        manifest = self._read_manifest(manifest_key)
        headers = self._conditional_headers(manifest, url)
        temp = self._new_temp()

        try:
            response = self._download(url, temp, headers)
            if response.status_code == 304 and not headers:
                raise LandingCacheError(
                    f"upstream returned 304 without conditional headers for {safe_url(url)}"
                )
            if response.status_code == 304 and headers:
                if self._exists(object_key):
                    return self._record(
                        LandingObject(
                            source_id=source_id,
                            url=url,
                            bucket=self._bucket,
                            object_key=object_key,
                            manifest_key=manifest_key,
                            cache_status="hit",
                            upstream_etag=_optional_text(manifest, "upstream_etag"),
                            upstream_last_modified=_optional_text(
                                manifest, "upstream_last_modified"
                            ),
                            size_bytes=_optional_int(manifest, "size_bytes"),
                        )
                    )
                # The 30-day landing TTL removed the object the manifest points
                # at; the conditional request cannot produce a body, so refetch.
                response = self._download(url, temp, None)
                if response.status_code == 304:
                    raise LandingCacheError(
                        f"upstream returned 304 without conditional headers for {safe_url(url)}"
                    )

            if response.status_code != 200:
                # A 204/206/300 body must never overwrite a valid cached archive.
                raise LandingCacheError(
                    f"unexpected upstream status {response.status_code} for {safe_url(url)}"
                )

            size_bytes = temp.tell()
            sha256 = _sha256(temp)
            content_type = response.headers.get("Content-Type", "application/octet-stream")
            self._put_archive(object_key, temp, size_bytes, content_type)

            upstream_etag = response.headers.get("ETag")
            upstream_last_modified = response.headers.get("Last-Modified")
            self._write_manifest(
                manifest_key,
                {
                    "schema_version": LANDING_SCHEMA_VERSION,
                    "source_id": source_id,
                    # Never persist a query string: it can carry a provider
                    # token, and the manifest is readable from the landing bucket.
                    "url": safe_url(url),
                    "url_sha256": url_sha256,
                    "object_key": object_key,
                    "upstream_etag": upstream_etag,
                    "upstream_last_modified": upstream_last_modified,
                    "sha256": sha256,
                    "size_bytes": size_bytes,
                    "content_type": content_type,
                    "fetched_at": datetime.now(UTC).isoformat(),
                },
            )
            return self._record(
                LandingObject(
                    source_id=source_id,
                    url=url,
                    bucket=self._bucket,
                    object_key=object_key,
                    manifest_key=manifest_key,
                    cache_status="refreshed",
                    upstream_etag=upstream_etag,
                    upstream_last_modified=upstream_last_modified,
                    size_bytes=size_bytes,
                )
            )
        finally:
            temp.close()
            Path(temp.name).unlink(missing_ok=True)

    @contextmanager
    def open(self, landing: LandingObject) -> Generator[IO[bytes]]:
        """Spool the cached archive to a seekable temp file.

        ``zipfile.ZipFile`` needs a seekable handle, and an S3 streaming body is
        not one. The temp file is always removed, including on failure.
        """
        temp = self._new_temp()
        try:
            self._guarded(
                f"failed to read {landing.object_key}",
                lambda: self._spool(landing, temp),
            )
            temp.flush()
            temp.seek(0)
            yield temp
        finally:
            temp.close()
            Path(temp.name).unlink(missing_ok=True)

    def close(self) -> None:
        """Close the S3 client only when this cache constructed it."""
        if self._owns_s3:
            with contextlib.suppress(Exception):
                self._s3.close()

    def _spool(self, landing: LandingObject, temp: IO[bytes]) -> None:
        response = self._s3.get_object(Bucket=landing.bucket, Key=landing.object_key)
        body = response["Body"]
        try:
            shutil.copyfileobj(body, temp, length=_CHUNK_SIZE)
        finally:
            with contextlib.suppress(Exception):
                body.close()

    def _new_temp(self) -> IO[bytes]:
        if self._tmp_dir is not None:
            self._tmp_dir.mkdir(parents=True, exist_ok=True)
        # The handle must outlive this call: it is the download sink and later
        # the S3 upload body. ``delete=False`` keeps ``.name`` usable for the
        # caller's unlink, which a plain ``os.fdopen`` handle does not expose.
        handle = tempfile.NamedTemporaryFile(  # noqa: SIM115
            prefix="canadian-buildings-landing-",
            suffix=".part",
            dir=self._tmp_dir,
            delete=False,
        )
        return handle

    def _download(
        self,
        url: str,
        sink: IO[bytes],
        headers: Mapping[str, str] | None,
    ) -> httpx.Response:
        return self._guarded(
            f"failed to download {safe_url(url)}",
            lambda: self._http.stream_to(url, sink, headers=headers),
        )

    def _put_archive(
        self,
        object_key: str,
        temp: IO[bytes],
        size_bytes: int,
        content_type: str,
    ) -> None:
        self._guarded(
            f"failed to upload {object_key}",
            lambda: self._s3.put_object(
                Bucket=self._bucket,
                Key=object_key,
                Body=temp,
                ContentLength=size_bytes,
                ContentType=content_type,
            ),
        )

    def _conditional_headers(
        self,
        manifest: Mapping[str, Any] | None,
        url: str,
    ) -> dict[str, str]:
        url_sha256 = hashlib.sha256(url.encode("utf-8")).hexdigest()
        if manifest is None or manifest.get("url_sha256") != url_sha256:
            return {}
        headers: dict[str, str] = {}
        etag = _optional_text(manifest, "upstream_etag")
        last_modified = _optional_text(manifest, "upstream_last_modified")
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        return headers

    def _read_manifest(self, key: str) -> dict[str, Any] | None:
        error: LandingCacheError | None = None
        response: dict[str, Any] | None = None
        try:
            response = self._s3.get_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            if _missing(exc):
                return None
            error = self._error(exc, f"failed to read {key}")
            del exc
        if error is not None:
            raise error from None
        if response is None:
            raise LandingCacheError(f"failed to read {key}: empty response")

        body = response["Body"]
        try:
            raw = self._guarded(f"failed to read {key}", body.read)
        finally:
            with contextlib.suppress(Exception):
                body.close()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError, TypeError, UnicodeDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        if data.get("schema_version") != LANDING_SCHEMA_VERSION:
            return None
        return data

    def _write_manifest(self, key: str, record: Mapping[str, Any]) -> None:
        payload = json.dumps(record, sort_keys=True).encode("utf-8")
        self._guarded(
            f"failed to write {key}",
            lambda: self._s3.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=payload,
                ContentType="application/json",
            ),
        )

    def _exists(self, key: str) -> bool:
        error: LandingCacheError | None = None
        try:
            self._s3.head_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            if _missing(exc):
                return False
            error = self._error(exc, f"failed to inspect {key}")
            del exc
        if error is not None:
            raise error from None
        return True

    def _record(self, landing: LandingObject) -> LandingObject:
        self._fetches.append(landing)
        return landing

    def _guarded(self, context: str, operation: Callable[[], T]) -> T:
        error: LandingCacheError | None = None
        try:
            return operation()
        except LandingCacheError:
            raise
        except Exception as exc:
            error = self._error(exc, context)
            del exc
        # Raised outside the ``except`` block: ``raise ... from None`` inside it
        # would re-attach the original exception as ``__context__`` and keep its
        # traceback locals reachable.
        assert error is not None
        raise error from None

    def _error(self, exc: Exception, context: str) -> LandingCacheError:
        detail = redact_secrets(str(exc), self._settings).strip()
        message = f"{context}: {type(exc).__name__}"
        if detail:
            message = f"{message}: {detail}"
        error = LandingCacheError(message)
        error.__context__ = None
        return error


def _optional_text(record: Mapping[str, Any] | None, key: str) -> str | None:
    if record is None:
        return None
    value = record.get(key)
    return value if isinstance(value, str) and value else None


def _optional_int(record: Mapping[str, Any] | None, key: str) -> int:
    if record is None:
        return 0
    value = record.get(key)
    return value if isinstance(value, int) and value >= 0 else 0

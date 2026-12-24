"""Retrying, rate-limited HTTP client shared by source ingest adapters.

Policy comes from ``ingestion/config/http_defaults.yaml`` through
``canadian_buildings.config.HttpDefaults``. Errors never carry a response body
and never carry a URL query string, so a provider token cannot reach logs.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import IO, Final
from urllib.parse import urlsplit, urlunsplit

import httpx

from canadian_buildings.config.models import HttpDefaults, RetryPolicy

from .errors import HttpError, IngestConfigError

_RETRY_AFTER: Final = "Retry-After"


@dataclass(frozen=True)
class HttpPolicy:
    """Resolved HTTP policy for one run."""

    user_agent: str
    timeout_seconds: float
    retry: RetryPolicy
    pacing_interval_ms: int


def http_policy(defaults: HttpDefaults, environ: Mapping[str, str]) -> HttpPolicy:
    """Resolve the user agent named by ``defaults.user_agent_env``.

    A missing or blank user agent fails closed: open-data providers need a
    contactable identity, and a silent default would hide a misconfigured run.
    """
    name = defaults.user_agent_env
    user_agent = environ.get(name, "").strip()
    if not user_agent:
        raise IngestConfigError(
            f"{name} must be set to a contact URL or email before live ingestion"
        )
    return HttpPolicy(
        user_agent=user_agent,
        timeout_seconds=float(defaults.timeout_seconds),
        retry=defaults.retry,
        pacing_interval_ms=defaults.pagination_interval_ms,
    )


def safe_url(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


class HttpClient:
    """A small retrying wrapper around ``httpx.Client``.

    Pacing is applied between top-level calls only. Retries use the configured
    exponential backoff, so a paginated adapter never pays the interval twice
    for one logical request.
    """

    def __init__(
        self,
        policy: HttpPolicy,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._policy = policy
        self._sleep = sleep
        self._clock = clock
        self._last_call: float | None = None
        self._client = httpx.Client(
            timeout=policy.timeout_seconds,
            headers={"User-Agent": policy.user_agent},
            follow_redirects=True,
            transport=transport,
        )

    def request(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        pacing_interval_ms: int | None = None,
    ) -> httpx.Response:
        """Perform a GET and return the buffered response.

        ``pacing_interval_ms`` lets an adapter honor a per-source pacing policy
        from ``cities.yaml`` without changing the shared global default.
        """
        self._pace(pacing_interval_ms)
        return self._send(url, headers=headers, sink=None)

    def stream_to(
        self,
        url: str,
        sink: IO[bytes],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """Stream a GET body into ``sink``.

        ``sink`` must be seekable because every attempt rewinds and truncates
        it. Without that, a retry after a mid-body transport error would append
        the second response to the first and cache a corrupt archive.
        """
        if not sink.seekable():
            raise IngestConfigError("stream_to requires a seekable sink")
        self._pace()
        return self._send(url, headers=headers, sink=sink)

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _pace(self, pacing_interval_ms: int | None = None) -> None:
        interval_ms = (
            self._policy.pacing_interval_ms if pacing_interval_ms is None else pacing_interval_ms
        )
        now = self._clock()
        if self._last_call is not None:
            wait = interval_ms / 1000.0 - (now - self._last_call)
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
        self._last_call = now

    def _delay(self, attempt: int, response: httpx.Response | None) -> float:
        retry = self._policy.retry
        if response is not None:
            header = response.headers.get(_RETRY_AFTER)
            if header is not None:
                try:
                    seconds = float(header.strip())
                except ValueError:
                    # HTTP-date or garbage: fall back to exponential backoff.
                    seconds = -1.0
                if seconds >= 0:
                    return min(seconds, retry.max_delay_ms / 1000.0)
        delay_ms = retry.base_delay_ms * (retry.backoff_multiplier ** (attempt - 1))
        return min(delay_ms, retry.max_delay_ms) / 1000.0

    def _send(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None,
        sink: IO[bytes] | None,
    ) -> httpx.Response:
        retry = self._policy.retry
        attempt = 1
        while True:
            if sink is not None:
                sink.seek(0)
                sink.truncate(0)
            try:
                with self._client.stream("GET", url, headers=headers) as response:
                    if response.status_code in retry.retry_status_codes:
                        if attempt >= retry.max_attempts:
                            raise HttpError(
                                f"GET {safe_url(url)} failed with "
                                f"{response.status_code} after {attempt} attempts"
                            )
                        delay = self._delay(attempt, response)
                        response.read()
                        attempt += 1
                        self._sleep(delay)
                        continue
                    if response.status_code >= 400:
                        raise HttpError(f"GET {safe_url(url)} failed with {response.status_code}")
                    if sink is not None:
                        for chunk in response.iter_bytes():
                            sink.write(chunk)
                        sink.flush()
                    else:
                        response.read()
                    return response
            except httpx.TransportError as exc:
                if attempt >= retry.max_attempts:
                    raise HttpError(
                        f"GET {safe_url(url)} failed with {type(exc).__name__} "
                        f"after {attempt} attempts"
                    ) from None
                self._sleep(self._delay(attempt, None))
                attempt += 1
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                # Non-retryable protocol errors (redirect loops, decode failures,
                # malformed URLs). Retrying cannot fix them and the response body
                # must never reach the message.
                raise HttpError(f"GET {safe_url(url)} failed with {type(exc).__name__}") from None

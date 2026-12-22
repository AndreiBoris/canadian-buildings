"""HTTP retry, backoff, pacing, and redaction contract."""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator
from typing import Any, cast

import httpx
import pytest

from canadian_buildings.config import load_http_defaults
from canadian_buildings.ingest.errors import HttpError, IngestConfigError
from canadian_buildings.ingest.http import HttpClient, http_policy

URL = "https://example.invalid/archive.zip"


def _policy():
    return http_policy(
        load_http_defaults(),
        {"APP_USER_AGENT": "canadian-buildings-test/0.0.0"},
    )


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> HttpClient:
    return HttpClient(
        _policy(),
        transport=httpx.MockTransport(handler),
        sleep=sleep if sleep is not None else (lambda _: None),
        clock=clock if clock is not None else (lambda: 0.0),
    )


def _sequence(
    responses: list[httpx.Response | Exception],
) -> tuple[Callable[[httpx.Request], httpx.Response], list[int]]:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        item = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    return handler, calls


def test_retries_retryable_statuses_with_exponential_backoff() -> None:
    sleeps: list[float] = []
    handler, calls = _sequence(
        [httpx.Response(503), httpx.Response(503), httpx.Response(200, content=b"ok")]
    )

    with _client(handler, sleep=sleeps.append) as client:
        response = client.request(URL)

    assert response.status_code == 200
    assert len(calls) == 3
    assert sleeps == [1.0, 2.0]


@pytest.mark.parametrize(("header", "expected"), [("7", 7.0), ("99999", 30.0)])
def test_retry_after_is_honored_and_clamped(header: str, expected: float) -> None:
    sleeps: list[float] = []
    handler, _ = _sequence(
        [
            httpx.Response(429, headers={"Retry-After": header}),
            httpx.Response(200, content=b"ok"),
        ]
    )

    with _client(handler, sleep=sleeps.append) as client:
        client.request(URL)

    assert sleeps == [expected]


def test_non_integer_retry_after_falls_back_to_backoff() -> None:
    sleeps: list[float] = []
    handler, _ = _sequence(
        [
            httpx.Response(503, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}),
            httpx.Response(200, content=b"ok"),
        ]
    )

    with _client(handler, sleep=sleeps.append) as client:
        client.request(URL)

    assert sleeps == [1.0]


@pytest.mark.parametrize("status", [403, 404])
def test_non_retryable_client_error_fails_fast(status: int) -> None:
    sleeps: list[float] = []
    handler, calls = _sequence([httpx.Response(status)])

    with (
        _client(handler, sleep=sleeps.append) as client,
        pytest.raises(HttpError, match=str(status)),
    ):
        client.request(URL)

    assert len(calls) == 1
    assert sleeps == []


def test_pacing_is_applied_between_calls_not_retries() -> None:
    sleeps: list[float] = []
    handler, _ = _sequence(
        [
            httpx.Response(503),
            httpx.Response(200, content=b"one"),
            httpx.Response(200, content=b"two"),
        ]
    )

    with _client(handler, sleep=sleeps.append) as client:
        client.request(URL)
        client.request(URL)

    assert sleeps == [1.0, 0.75]


def test_per_request_pacing_override_is_honored() -> None:
    sleeps: list[float] = []
    handler, _ = _sequence([httpx.Response(200), httpx.Response(200)])

    with _client(handler, sleep=sleeps.append) as client:
        client.request(URL, pacing_interval_ms=500)
        client.request(URL, pacing_interval_ms=500)

    assert sleeps == [0.5]


def test_exhausted_retries_raise_status_only_error() -> None:
    sleeps: list[float] = []
    handler, calls = _sequence([httpx.Response(503, content=b"internal-error-body")])

    with (
        _client(handler, sleep=sleeps.append) as client,
        pytest.raises(HttpError, match="after 4 attempts") as exc_info,
    ):
        client.request(URL)

    assert len(calls) == 4
    assert sleeps == [1.0, 2.0, 4.0]
    assert "internal-error-body" not in str(exc_info.value)


def test_transport_errors_are_retried() -> None:
    sleeps: list[float] = []
    handler, calls = _sequence(
        [
            httpx.ConnectError("boom"),
            httpx.ReadTimeout("slow"),
            httpx.Response(200, content=b"ok"),
        ]
    )

    with _client(handler, sleep=sleeps.append) as client:
        response = client.request(URL)

    assert response.status_code == 200
    assert len(calls) == 3
    assert sleeps == [1.0, 2.0]


@pytest.mark.parametrize(
    "error",
    [
        httpx.TooManyRedirects("redirect loop"),
        httpx.DecodingError("bad encoding"),
        httpx.InvalidURL("not a url"),
    ],
)
def test_non_retryable_protocol_errors_fail_fast(error: Exception) -> None:
    sleeps: list[float] = []
    handler, calls = _sequence([error])

    with (
        _client(handler, sleep=sleeps.append) as client,
        pytest.raises(HttpError, match=type(error).__name__),
    ):
        client.request(URL)

    assert len(calls) == 1
    assert sleeps == []


def test_partial_body_transport_error_does_not_leak_bytes() -> None:
    def _partial() -> Iterator[bytes]:
        yield b"partial-bytes"
        raise httpx.ReadError("connection dropped")

    responses: list[Any] = [
        httpx.Response(200, content=_partial()),
        httpx.Response(200, content=b"second"),
    ]
    handler, calls = _sequence(responses)
    sink = io.BytesIO()

    with _client(handler) as client:
        response = client.stream_to(URL, sink)

    assert response.status_code == 200
    assert len(calls) == 2
    assert sink.getvalue() == b"second"


def test_stream_to_requires_seekable_sink() -> None:
    class Unseekable(io.RawIOBase):
        def seekable(self) -> bool:
            return False

        def writable(self) -> bool:
            return True

        def write(self, data: Any) -> int:
            return len(data)

    handler, _ = _sequence([httpx.Response(200, content=b"ok")])

    with _client(handler) as client, pytest.raises(IngestConfigError, match="seekable"):
        client.stream_to(URL, cast(Any, Unseekable()))


def test_missing_user_agent_fails_closed() -> None:
    with pytest.raises(IngestConfigError, match="APP_USER_AGENT"):
        http_policy(load_http_defaults(), {"APP_USER_AGENT": "   "})


def test_error_message_strips_query_string() -> None:
    handler, _ = _sequence([httpx.Response(403)])

    with _client(handler) as client, pytest.raises(HttpError) as exc_info:
        client.request(f"{URL}?token=super-secret-token")

    assert "super-secret-token" not in str(exc_info.value)
    assert "token=" not in str(exc_info.value)

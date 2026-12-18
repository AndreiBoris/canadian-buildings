"""Live versus fixture mode precedence."""

from __future__ import annotations

import pytest

from canadian_buildings.ingest.modes import resolve_data_mode


@pytest.mark.parametrize(
    ("offline", "use_fixtures_value", "expected"),
    [
        (True, None, "fixtures"),
        (True, "false", "fixtures"),
        (True, "true", "fixtures"),
        (True, "maybe", "fixtures"),
        (False, None, "live"),
        (False, "false", "live"),
        (False, "true", "fixtures"),
    ],
)
def test_precedence_matrix(
    offline: bool,
    use_fixtures_value: str | None,
    expected: str,
) -> None:
    environ = {} if use_fixtures_value is None else {"USE_FIXTURES": use_fixtures_value}

    assert resolve_data_mode(offline=offline, environ=environ) == expected


def test_invalid_use_fixtures_fails_closed_in_live_mode() -> None:
    with pytest.raises(ValueError, match="USE_FIXTURES"):
        resolve_data_mode(offline=False, environ={"USE_FIXTURES": "maybe"})

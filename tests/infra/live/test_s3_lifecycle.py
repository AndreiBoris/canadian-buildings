"""Live bucket-lifecycle separation contract for Garage."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, cast

import pytest

from infra.bootstrap_garage import GarageAdminClient
from infra.settings import AdminSettings

pytestmark = [pytest.mark.infra, pytest.mark.infra_storage]


@pytest.fixture(scope="module")
def garage_admin(admin_settings: AdminSettings) -> Iterator[GarageAdminClient]:
    client = GarageAdminClient(
        admin_settings.garage.url,
        admin_settings.garage.token.get_secret_value(),
    )
    try:
        yield client
    finally:
        client.close()


def _lifecycle_rules(info: dict[str, Any] | None) -> list[dict[str, Any]]:
    assert info is not None
    rules = info.get("lifecycleRules") or []
    if isinstance(rules, dict):
        rules = rules.get("Rules") or rules.get("rules") or []
    assert isinstance(rules, list)
    return [cast(dict[str, Any], rule) for rule in rules if isinstance(rule, dict)]


def test_landing_has_the_only_lifecycle_rule(garage_admin: GarageAdminClient) -> None:
    landing = _lifecycle_rules(garage_admin.get_bucket_info("landing"))
    warehouse = _lifecycle_rules(garage_admin.get_bucket_info("warehouse"))
    serving = _lifecycle_rules(garage_admin.get_bucket_info("serving"))

    assert len(landing) == 1
    rule = landing[0]
    assert rule["Status"] == "Enabled"
    assert rule["Expiration"]["Days"] == 30
    assert warehouse == []
    assert serving == []

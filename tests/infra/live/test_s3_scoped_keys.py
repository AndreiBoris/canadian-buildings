"""Live scoped-key isolation contract for the Garage S3 buckets."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from botocore.exceptions import ClientError

from canadian_buildings.lakehouse.clients import S3_ROLES, S3Role, get_s3_client
from canadian_buildings.lakehouse.settings import LakehouseSettings

pytestmark = pytest.mark.infra

PROBE_PREFIX = "_verify_infra"


@pytest.fixture(scope="module")
def clients(lakehouse_settings: LakehouseSettings) -> Iterator[dict[S3Role, Any]]:
    clients: dict[S3Role, Any] = {}
    for role in S3_ROLES:
        typed_role = cast(S3Role, role)
        clients[typed_role] = get_s3_client(typed_role, lakehouse_settings)
    try:
        yield clients
    finally:
        for client in clients.values():
            client.close()


def _buckets(settings: LakehouseSettings) -> dict[S3Role, str]:
    return {
        "landing_rw": settings.buckets.landing,
        "warehouse_rw": settings.buckets.warehouse,
        "serving_rw": settings.buckets.serving,
    }


def _assert_access_denied(exc_info: pytest.ExceptionInfo[ClientError]) -> None:
    response = exc_info.value.response
    assert response["ResponseMetadata"]["HTTPStatusCode"] == 403
    assert response["Error"]["Code"] == "AccessDenied"


def _assert_not_found(exc_info: pytest.ExceptionInfo[ClientError]) -> None:
    response = exc_info.value.response
    assert response["ResponseMetadata"]["HTTPStatusCode"] == 404
    assert response["Error"]["Code"] in {"NoSuchKey", "404", "NotFound"}


def _delete_if_present(client: Any, bucket: str, key: str) -> None:
    try:
        client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
            return
        raise
    client.delete_object(Bucket=bucket, Key=key)


def _delete_bucket_if_present(client: Any, bucket: str) -> None:
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
            return
        raise
    client.delete_bucket(Bucket=bucket)


def test_scoped_keys_are_confined_to_their_bucket(
    clients: dict[S3Role, Any],
    lakehouse_settings: LakehouseSettings,
) -> None:
    buckets = _buckets(lakehouse_settings)
    run_id = uuid.uuid4().hex
    sentinel_key = f"{PROBE_PREFIX}/{run_id}/sentinel.txt"
    denied_key = f"{PROBE_PREFIX}/{run_id}/denied.txt"

    try:
        for role, bucket in buckets.items():
            clients[role].put_object(Bucket=bucket, Key=sentinel_key, Body=b"sentinel")

        for role, bucket in buckets.items():
            body = clients[role].get_object(Bucket=bucket, Key=sentinel_key)["Body"].read()
            assert body == b"sentinel"

            for other_role, other_bucket in buckets.items():
                if other_role == role:
                    continue

                with pytest.raises(ClientError) as read_error:
                    clients[role].get_object(Bucket=other_bucket, Key=sentinel_key)
                _assert_access_denied(read_error)

                with pytest.raises(ClientError) as write_error:
                    clients[role].put_object(
                        Bucket=other_bucket,
                        Key=denied_key,
                        Body=b"denied",
                    )
                _assert_access_denied(write_error)

                with pytest.raises(ClientError) as absent_error:
                    clients[other_role].head_object(Bucket=other_bucket, Key=denied_key)
                _assert_not_found(absent_error)
    finally:
        for role, bucket in buckets.items():
            _delete_if_present(clients[role], bucket, sentinel_key)
            _delete_if_present(clients[role], bucket, denied_key)


def test_scoped_keys_cannot_manage_lifecycle(
    clients: dict[S3Role, Any],
    lakehouse_settings: LakehouseSettings,
) -> None:
    buckets = _buckets(lakehouse_settings)
    disabled_rule = {
        "Rules": [
            {
                "ID": "verify-infra-disabled",
                "Status": "Disabled",
                "Filter": {"Prefix": ""},
                "Expiration": {"Days": 1},
            }
        ]
    }

    for role, bucket in buckets.items():
        client = clients[role]

        with pytest.raises(ClientError) as read_error:
            client.get_bucket_lifecycle_configuration(Bucket=bucket)
        _assert_access_denied(read_error)

        with pytest.raises(ClientError) as put_error:
            client.put_bucket_lifecycle_configuration(
                Bucket=bucket,
                LifecycleConfiguration=disabled_rule,
            )
        _assert_access_denied(put_error)

        with pytest.raises(ClientError) as delete_error:
            client.delete_bucket_lifecycle(Bucket=bucket)
        _assert_access_denied(delete_error)


def test_scoped_keys_cannot_delete_or_create_buckets(
    clients: dict[S3Role, Any],
    lakehouse_settings: LakehouseSettings,
) -> None:
    buckets = _buckets(lakehouse_settings)
    run_id = uuid.uuid4().hex
    probe_key = f"{PROBE_PREFIX}/{run_id}/bucket-guard.txt"

    try:
        for role, bucket in buckets.items():
            client = clients[role]
            client.put_object(Bucket=bucket, Key=probe_key, Body=b"guard")

            with pytest.raises(ClientError) as delete_error:
                client.delete_bucket(Bucket=bucket)
            _assert_access_denied(delete_error)

            new_bucket = f"verify-infra-{run_id}-{role.replace('_', '-')}"
            created = False
            try:
                # The flag must flip immediately if the denied call unexpectedly
                # succeeds, so the finally block can remove the probe bucket.
                with pytest.raises(ClientError) as create_error:  # noqa: PT012
                    client.create_bucket(Bucket=new_bucket)
                    created = True
                _assert_access_denied(create_error)
            finally:
                if created:
                    _delete_bucket_if_present(client, new_bucket)
    finally:
        for role, bucket in buckets.items():
            _delete_if_present(clients[role], bucket, probe_key)


def test_default_settings_factory_reads_authoritative_env(
    lakehouse_settings: LakehouseSettings,
) -> None:
    client: Any = get_s3_client("warehouse_rw")
    bucket = lakehouse_settings.buckets.warehouse
    key = f"{PROBE_PREFIX}/{uuid.uuid4().hex}/default-settings.txt"
    try:
        assert client.meta.endpoint_url == lakehouse_settings.s3_endpoint
        assert client.meta.region_name == lakehouse_settings.s3_region

        client.put_object(Bucket=bucket, Key=key, Body=b"default-settings")
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        assert body == b"default-settings"
    finally:
        _delete_if_present(client, bucket, key)
        client.close()

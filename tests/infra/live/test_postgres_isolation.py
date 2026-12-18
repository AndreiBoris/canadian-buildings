"""Live Postgres 18 role-isolation contract."""

from __future__ import annotations

import uuid
from typing import Final

import psycopg
import pytest
from psycopg import sql

from infra.settings import AdminSettings, PostgresAdminSettings

pytestmark = [pytest.mark.infra, pytest.mark.infra_storage]

POSTGRES_HOST: Final = "127.0.0.1"
POSTGRES_PORT: Final = 5432
ROLE_DATABASES: Final = {
    "lakekeeper": "catalog_db",
    "dagster": "dagster_db",
    "marquez": "marquez_db",
}


def _password(postgres: PostgresAdminSettings, role: str) -> str:
    if role == "lakekeeper":
        return postgres.lakekeeper_password.get_secret_value()
    if role == "dagster":
        return postgres.dagster_password.get_secret_value()
    return postgres.marquez_password.get_secret_value()


def _connect(
    *,
    user: str,
    password: str,
    dbname: str,
    autocommit: bool = False,
) -> psycopg.Connection:
    return psycopg.connect(
        host=POSTGRES_HOST,
        port=POSTGRES_PORT,
        user=user,
        password=password,
        dbname=dbname,
        connect_timeout=5,
        autocommit=autocommit,
    )


def test_postgres_18_roles_are_non_superusers(admin_settings: AdminSettings) -> None:
    postgres = admin_settings.postgres
    superuser_password = postgres.superuser_password.get_secret_value()

    with _connect(
        user="postgres",
        password=superuser_password,
        dbname="postgres",
    ) as connection:
        version = connection.execute("SHOW server_version").fetchone()
        assert version is not None
        assert version[0].startswith("18.")

        rows = connection.execute(
            "SELECT rolname, rolsuper FROM pg_roles WHERE rolname = ANY(%s)",
            (list(ROLE_DATABASES),),
        ).fetchall()

    assert {row[0] for row in rows} == set(ROLE_DATABASES)
    assert all(row[1] is False for row in rows)


def test_roles_are_confined_to_their_own_database(admin_settings: AdminSettings) -> None:
    postgres = admin_settings.postgres
    table_name = f"verify_infra_{uuid.uuid4().hex}"
    databases = set(ROLE_DATABASES.values())

    for role, own_database in ROLE_DATABASES.items():
        password = _password(postgres, role)

        with _connect(
            user=role,
            password=password,
            dbname=own_database,
            autocommit=True,
        ) as connection:
            try:
                connection.execute(
                    sql.SQL("CREATE TABLE public.{} (id integer)").format(
                        sql.Identifier(table_name)
                    )
                )
                created = connection.execute(
                    sql.SQL("SELECT to_regclass(%s)"),
                    (f"public.{table_name}",),
                ).fetchone()
                assert created is not None
                assert created[0] is not None
            finally:
                connection.execute(
                    sql.SQL("DROP TABLE IF EXISTS public.{}").format(sql.Identifier(table_name))
                )

        for other_database in databases - {own_database}:
            try:
                unexpected = _connect(
                    user=role,
                    password=password,
                    dbname=other_database,
                )
            except psycopg.OperationalError as exc:
                message = str(exc)
                assert "permission denied" in message
                assert password not in message
            else:
                unexpected.close()
                pytest.fail(f"{role} connected to {other_database}")

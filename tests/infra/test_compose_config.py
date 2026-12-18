"""Offline invariants for the local storage and catalog Compose stack."""

from __future__ import annotations

import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any, Final, cast

import yaml

from canadian_buildings.env_file import parse_env_text

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
COMPOSE_PATH: Final = REPO_ROOT / "infra" / "docker-compose.yml"
GARAGE_CONFIG_PATH: Final = REPO_ROOT / "infra" / "garage.toml"
POSTGRES_INIT_PATH: Final = REPO_ROOT / "infra" / "postgres" / "10-create-databases.sh"
MAKEFILE_PATH: Final = REPO_ROOT / "Makefile"
ENV_EXAMPLE_PATH: Final = REPO_ROOT / ".env.example"

EXPECTED_IMAGES: Final[dict[str, re.Pattern[str]]] = {
    "garage": re.compile(r"^dxflrs/garage:v2\.\d+\.\d+$"),
    "postgres": re.compile(r"^postgres:18\.\d+-alpine$"),
    "lakekeeper-migrate": re.compile(r"^quay\.io/lakekeeper/catalog:v0\.\d+\.\d+$"),
    "lakekeeper": re.compile(r"^quay\.io/lakekeeper/catalog:v0\.\d+\.\d+$"),
    "redpanda": re.compile(r"^redpandadata/redpanda:v\d+\.\d+\.\d+$"),
}
EXPECTED_PORTS: Final[dict[str, set[str]]] = {
    "garage": {"127.0.0.1:3900:3900", "127.0.0.1:3903:3903"},
    "postgres": {"127.0.0.1:5432:5432"},
    "lakekeeper": {"127.0.0.1:8181:8181"},
    "redpanda": {"127.0.0.1:19092:19092"},
}
DATABASE_OWNERS: Final = (
    ("catalog_db", "lakekeeper"),
    ("dagster_db", "dagster"),
    ("marquez_db", "marquez"),
)
LAKEKEEPER_EXTENSIONS: Final = (
    '"uuid-ossp"',
    "pgcrypto",
    "pg_trgm",
    "btree_gin",
    "btree_gist",
)
FORBIDDEN_GARAGE_SECRET_KEYS: Final = (
    "rpc_secret",
    "rpc_secret_file",
    "admin_token",
    "admin_token_file",
    "metrics_token",
    "metrics_token_file",
)
SHARED_LAKEKEEPER_ENV: Final = (
    "LAKEKEEPER__PG_HOST_W",
    "LAKEKEEPER__PG_PORT",
    "LAKEKEEPER__PG_USER",
    "LAKEKEEPER__PG_PASSWORD",
    "LAKEKEEPER__PG_DATABASE",
    "LAKEKEEPER__PG_ENCRYPTION_KEY",
)
ENV_VAR_RE: Final = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)")


def _compose() -> dict[str, Any]:
    data = yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return cast(dict[str, Any], data)


def _services() -> dict[str, Any]:
    services = _compose().get("services")
    assert isinstance(services, dict)
    return cast(dict[str, Any], services)


def _service(name: str) -> dict[str, Any]:
    service = _services().get(name)
    assert isinstance(service, dict), f"missing service: {name}"
    return cast(dict[str, Any], service)


def _volume_targets(service: dict[str, Any]) -> set[str]:
    targets: set[str] = set()
    for volume in service.get("volumes") or []:
        assert isinstance(volume, str)
        parts = volume.split(":")
        if len(parts) > 1:
            targets.add(parts[1])
    return targets


def _network_aliases(service: dict[str, Any]) -> set[str]:
    aliases: set[str] = set()
    networks = service.get("networks") or {}
    if isinstance(networks, dict):
        for config in networks.values():
            if isinstance(config, dict):
                aliases.update(config.get("aliases") or [])
    return aliases


def _toml_keys(table: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for key, value in table.items():
        keys.add(key)
        if isinstance(value, dict):
            keys.update(_toml_keys(cast(dict[str, Any], value)))
    return keys


def test_images_are_pinned() -> None:
    services = _services()
    assert set(services) == set(EXPECTED_IMAGES)
    for name, pattern in EXPECTED_IMAGES.items():
        image = services[name]["image"]
        assert isinstance(image, str)
        assert pattern.fullmatch(image), f"{name} image is not pinned: {image}"
    assert services["lakekeeper-migrate"]["image"] == services["lakekeeper"]["image"]


def test_all_published_ports_bind_loopback() -> None:
    for name, service in _services().items():
        for port in service.get("ports") or []:
            assert isinstance(port, str)
            assert port.startswith("127.0.0.1:"), f"{name} publishes {port}"


def test_expected_port_mappings() -> None:
    services = _services()
    for name, expected in EXPECTED_PORTS.items():
        assert set(services[name]["ports"]) == expected
    for name in services:
        if name not in EXPECTED_PORTS:
            assert not services[name].get("ports"), f"{name} should not publish ports"


def test_postgres_volume_uses_pg18_layout() -> None:
    postgres = _service("postgres")
    targets = _volume_targets(postgres)
    assert "/var/lib/postgresql" in targets
    assert "/var/lib/postgresql/data" not in targets
    assert "./postgres:/docker-entrypoint-initdb.d:ro" in postgres["volumes"]


def test_garage_has_s3_local_alias() -> None:
    assert "s3.local" in _network_aliases(_service("garage"))


def test_long_running_services_have_healthchecks() -> None:
    for name in ("garage", "postgres", "lakekeeper", "redpanda"):
        healthcheck = _service(name).get("healthcheck")
        assert isinstance(healthcheck, dict), f"{name} has no healthcheck"
        assert healthcheck.get("test"), f"{name} healthcheck has no test"
        assert healthcheck.get("disable") is not True


def test_garage_healthcheck_uses_rpc_status() -> None:
    healthcheck = _service("garage")["healthcheck"]
    assert healthcheck["test"] == ["CMD", "/garage", "-c", "/etc/garage.toml", "status"]


def test_services_are_assigned_to_logical_profiles() -> None:
    expected = {
        "garage": ["storage"],
        "postgres": ["storage"],
        "lakekeeper-migrate": ["storage"],
        "lakekeeper": ["storage"],
        "redpanda": ["streaming"],
    }
    assert set(_services()) == set(expected)
    for name, profiles in expected.items():
        assert _service(name)["profiles"] == profiles


def test_redpanda_command_pins_memory_and_listeners() -> None:
    command = _service("redpanda")["command"]
    assert isinstance(command, list)
    assert command[command.index("--memory") + 1] == "512M"
    assert command[command.index("--set") + 1] == "redpanda.auto_create_topics_enabled=false"

    kafka_addr = command[command.index("--kafka-addr") + 1]
    assert "internal://0.0.0.0:9092" in kafka_addr
    assert "external://0.0.0.0:19092" in kafka_addr

    advertised = command[command.index("--advertise-kafka-addr") + 1]
    assert "internal://redpanda:9092" in advertised
    assert "external://127.0.0.1:19092" in advertised


def test_redpanda_uses_named_data_volume() -> None:
    assert "redpanda-data:/var/lib/redpanda/data" in _service("redpanda")["volumes"]
    volumes = _compose().get("volumes")
    assert isinstance(volumes, dict)
    assert "redpanda-data" in volumes


def test_redpanda_healthcheck_uses_rpk_cluster_health() -> None:
    healthcheck = _service("redpanda")["healthcheck"]
    assert healthcheck["test"][0] == "CMD-SHELL"
    assert "rpk cluster health" in healthcheck["test"][1]
    assert "Healthy:.*true" in healthcheck["test"][1]


def test_migrate_gates_lakekeeper() -> None:
    services = _services()
    migrate = services["lakekeeper-migrate"]
    assert migrate["command"] == ["migrate"]
    assert migrate["restart"] == "no"
    assert not migrate.get("ports")
    assert migrate["depends_on"]["postgres"]["condition"] == "service_healthy"

    depends_on = services["lakekeeper"]["depends_on"]
    assert depends_on["lakekeeper-migrate"]["condition"] == "service_completed_successfully"
    assert depends_on["postgres"]["condition"] == "service_healthy"


def test_garage_config_is_secret_free() -> None:
    config = tomllib.loads(GARAGE_CONFIG_PATH.read_text(encoding="utf-8"))
    keys = _toml_keys(config)
    for forbidden in FORBIDDEN_GARAGE_SECRET_KEYS:
        assert forbidden not in keys

    garage_env = _service("garage")["environment"]
    assert garage_env["GARAGE_RPC_SECRET"].startswith("${GARAGE_RPC_SECRET")
    assert garage_env["GARAGE_ADMIN_TOKEN"].startswith("${GARAGE_ADMIN_TOKEN")


def test_garage_config_locks_single_node_region() -> None:
    config = tomllib.loads(GARAGE_CONFIG_PATH.read_text(encoding="utf-8"))
    assert config["replication_factor"] == 1
    assert config["db_engine"] == "sqlite"
    assert config["s3_api"]["api_bind_addr"] == "[::]:3900"
    assert config["s3_api"]["s3_region"] == "garage"
    assert config["admin"]["api_bind_addr"] == "[::]:3903"


def test_postgres_init_creates_owned_databases() -> None:
    script = POSTGRES_INIT_PATH.read_text(encoding="utf-8")
    assert "CREATE DATABASE %I OWNER %I" in script
    for database, role in DATABASE_OWNERS:
        assert f"('{database}', '{role}')" in script
    assert POSTGRES_INIT_PATH.stat().st_mode & 0o111


def test_postgres_init_revokes_public_database_access() -> None:
    script = POSTGRES_INIT_PATH.read_text(encoding="utf-8")
    for database, _ in DATABASE_OWNERS:
        assert f"REVOKE ALL ON DATABASE {database} FROM PUBLIC;" in script


def test_catalog_db_extensions_are_precreated() -> None:
    script = POSTGRES_INIT_PATH.read_text(encoding="utf-8")
    for extension in LAKEKEEPER_EXTENSIONS:
        assert f"CREATE EXTENSION IF NOT EXISTS {extension};" in script


def test_makefile_exposes_infra_targets() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    for target in (
        "infra-up",
        "infra-down",
        "infra-reset",
        "infra-logs",
        "infra-bootstrap",
        "infra-bootstrap-garage",
        "infra-bootstrap-lakekeeper",
    ):
        assert re.search(rf"^{re.escape(target)}:", makefile, re.MULTILINE)


def test_infra_bootstrap_targets_are_phony() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    match = re.search(r"^\.PHONY: (.+)$", makefile, re.MULTILINE)
    assert match is not None
    targets = set(match.group(1).split())
    for target in (
        "infra-bootstrap",
        "infra-bootstrap-garage",
        "infra-bootstrap-lakekeeper",
    ):
        assert target in targets


def test_makefile_help_lists_bootstrap_targets() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    match = re.search(r"^help:\n(?P<recipe>(?:\t.*\n)+)", makefile, re.MULTILINE)
    assert match is not None
    help_text = match.group("recipe")
    assert "make infra-bootstrap-garage" in help_text
    assert "make infra-bootstrap-lakekeeper" in help_text
    assert "make infra-bootstrap " in help_text
    assert "INFRA_PROFILES" in help_text
    assert "SERVICES" in help_text
    assert "SERVICE=" not in help_text


def test_infra_env_file_uses_shared_write_path() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    block = re.search(
        r"^INFRA_ENV_FILE \?=.*?(?=^INFRA_COMPOSE =)",
        makefile,
        re.MULTILINE | re.DOTALL,
    )
    assert block is not None
    text = block.group(0)
    assert "CANADIAN_BUILDINGS_ENV_FILE" in text
    assert "XDG_CONFIG_HOME" in text
    assert "REPO_ROOT)/.env" not in text


def test_infra_bootstrap_garage_uses_shared_env_file() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    assert (
        "uv run --frozen python -m infra.bootstrap_garage --env-file "
        '"$(INFRA_ENV_FILE)"' in makefile
    )


def test_infra_bootstrap_lakekeeper_uses_shared_env_file() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    assert (
        "uv run --frozen python -m infra.bootstrap_lakekeeper --env-file "
        '"$(INFRA_ENV_FILE)"' in makefile
    )
    assert "LAKEKEEPER_BOOTSTRAP_ARGS ?=" in makefile


def test_infra_bootstrap_runs_garage_then_lakekeeper_without_starting_compose() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    match = re.search(
        r"^infra-bootstrap:[^\n]*\n(?P<recipe>(?:\t.*\n)*)",
        makefile,
        re.MULTILINE,
    )
    assert match is not None
    block = match.group(0)
    assert block.index("infra-bootstrap-garage") < block.index("infra-bootstrap-lakekeeper")
    assert "infra-up" not in block
    assert "infra.bootstrap_redpanda" in block
    assert "$(filter storage,$(INFRA_PROFILES))" in block
    assert "$(filter streaming,$(INFRA_PROFILES))" in block


def test_infra_profiles_default_and_service_subset_contract() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    assert "INFRA_PROFILES ?= storage streaming" in makefile
    assert "SERVICES ?=" in makefile
    assert "INFRA_PROFILE_MARKER_storage := infra_storage" in makefile
    assert "INFRA_PROFILE_MARKER_streaming := infra_streaming" in makefile
    assert "$(subst $(space), or ,$(strip $(INFRA_VERIFY_MARKERS)))" in makefile


def test_infra_targets_have_profile_validation_wiring() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    for target in ("infra-up", "infra-logs", "infra-bootstrap"):
        match = re.search(rf"^{re.escape(target)}:([^\n]*)\n", makefile, re.MULTILINE)
        assert match is not None, target
        assert "check-infra-profiles" in match.group(1), target

    down = re.search(r"^infra-down:([^\n]*)\n", makefile, re.MULTILINE)
    assert down is not None
    assert "check-infra-profiles" not in down.group(1)


def test_infra_up_and_logs_honor_profiles_and_services() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    for target in ("infra-up", "infra-logs"):
        match = re.search(
            rf"^{re.escape(target)}:[^\n]*\n(?P<recipe>(?:\t.*\n)*)",
            makefile,
            re.MULTILINE,
        )
        assert match is not None, target
        block = match.group(0)
        assert "$(INFRA_PROFILE_ARGS)" in block
        assert "$(SERVICES)" in block
        assert "$(SERVICE)" not in block


def test_infra_down_and_reset_tear_down_every_profile() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    down = re.search(
        r"^infra-down:[^\n]*\n(?P<recipe>(?:\t.*\n)*)",
        makefile,
        re.MULTILINE,
    )
    assert down is not None
    assert "--profile '*'" in down.group(0)
    assert "$(INFRA_PROFILE_ARGS)" not in down.group(0)
    assert "$(SERVICES)" not in down.group(0)

    reset = re.search(
        r"^infra-reset:[^\n]*\n(?P<recipe>(?:\t.*\n)*)",
        makefile,
        re.MULTILINE,
    )
    assert reset is not None
    block = reset.group(0)
    assert block.index("down -v --remove-orphans") < block.index("up -d --wait")
    assert "--profile '*'" in block
    assert "$(INFRA_PROFILE_ARGS)" in block
    assert "$(SERVICES)" not in block


def test_infra_reset_validates_profiles_before_destroying() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    match = re.search(r"^infra-reset:([^\n]*)\n", makefile, re.MULTILINE)
    assert match is not None
    assert "check-infra-profiles" in match.group(1)


def test_check_infra_profiles_fails_closed() -> None:
    def run(value: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "make",
                "--no-print-directory",
                "check-infra-profiles",
                f"INFRA_PROFILES={value}",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    for value in ("", "unknown", "storage unknown"):
        result = run(value)
        assert result.returncode != 0, value
        assert "INFRA_PROFILES" in result.stderr

    for value in ("storage", "streaming", "storage streaming"):
        assert run(value).returncode == 0, value


def test_infra_readme_documents_profiles_and_streaming() -> None:
    readme = (REPO_ROOT / "infra" / "README.md").read_text(encoding="utf-8")
    assert "INFRA_PROFILES" in readme
    assert "SERVICES" in readme
    assert "Redpanda" in readme
    assert "infra.bootstrap_redpanda" in readme or "bootstrap_redpanda.py" in readme


def test_infra_compose_is_recursive_and_guards_empty_env_file() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    assert re.search(r"^INFRA_COMPOSE =", makefile, re.MULTILINE)
    assert not re.search(r"^INFRA_COMPOSE :=", makefile, re.MULTILINE)
    assert "could not resolve INFRA_ENV_FILE" in makefile


def _infra_env_keys(makefile: str) -> set[str]:
    match = re.search(r"^INFRA_ENV_KEYS := (.+)$", makefile, re.MULTILINE)
    assert match is not None
    return set(match.group(1).split())


def test_env_var_regex_extracts_parameter_expansions() -> None:
    text = "${A} ${B:?missing} ${C:-default} $${D} $${E:?missing}"
    assert ENV_VAR_RE.findall(text) == ["A", "B", "C"]


def test_infra_env_keys_cover_compose_refs() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    refs = set(ENV_VAR_RE.findall(COMPOSE_PATH.read_text(encoding="utf-8")))
    assert _infra_env_keys(makefile) == refs


def test_infra_compose_unsets_managed_secrets() -> None:
    makefile = MAKEFILE_PATH.read_text(encoding="utf-8")
    assert _infra_env_keys(makefile)
    assert "INFRA_COMPOSE = env " in makefile
    assert "$(foreach key,$(INFRA_ENV_KEYS),-u $(key))" in makefile


def test_compose_env_vars_are_declared_in_env_example() -> None:
    refs = set(ENV_VAR_RE.findall(COMPOSE_PATH.read_text(encoding="utf-8")))
    declared = set(parse_env_text(ENV_EXAMPLE_PATH.read_text(encoding="utf-8")))
    assert refs <= declared, f"undeclared: {sorted(refs - declared)}"


def test_lakekeeper_services_share_database_env() -> None:
    migrate_env = _service("lakekeeper-migrate")["environment"]
    server_env = _service("lakekeeper")["environment"]
    for key in SHARED_LAKEKEEPER_ENV:
        assert migrate_env[key] == server_env[key]
    assert migrate_env["LAKEKEEPER__PG_HOST_W"] == "postgres"
    assert migrate_env["LAKEKEEPER__PG_PORT"] == "5432"
    assert migrate_env["LAKEKEEPER__PG_USER"] == "lakekeeper"
    assert migrate_env["LAKEKEEPER__PG_DATABASE"] == "catalog_db"
    assert "LAKEKEEPER__PG_DATABASE_URL_WRITE" not in migrate_env
    assert "LAKEKEEPER__PG_DATABASE_URL_WRITE" not in server_env
    assert "LAKEKEEPER__BASE_URI" not in server_env

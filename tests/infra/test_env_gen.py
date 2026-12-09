"""Merge-only infrastructure secret generation tests."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from canadian_buildings.env_file import parse_env_text
from canadian_buildings.lakehouse.settings import (
    ENV_LANDING_RW_ACCESS_KEY_ID,
    RUNTIME_KEY_ENV_NAMES,
    LakehouseSettings,
)
from infra.env_gen import (
    MANAGED_KEYS,
    TEMPLATE_PATH,
    _format_value,
    generate_env,
    main,
)
from infra.settings import ADMIN_SECRET_ENV_NAMES, AdminSettings

REPO_ROOT = Path(__file__).resolve().parents[2]
ACCESS_KEY_RE = re.compile(r"^GK[0-9a-f]{24}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _values(path: Path) -> dict[str, str]:
    return parse_env_text(path.read_text(encoding="utf-8"))


def test_first_run_generates_all_managed_keys(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    result = generate_env(target)
    values = _values(target)

    assert result.generated == len(MANAGED_KEYS)
    assert result.preserved == 0
    assert result.added == 0
    for managed in MANAGED_KEYS:
        assert values[managed.name]
    assert target.stat().st_mode & 0o777 == 0o600


def test_second_run_preserves_existing_values(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    generate_env(target)
    before = target.read_bytes()
    result = generate_env(target)

    assert target.read_bytes() == before
    assert result.generated == 0
    assert result.preserved == len(MANAGED_KEYS)


def test_second_run_preserves_custom_managed_value(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    generate_env(target)
    managed = MANAGED_KEYS[0]
    current = _values(target)[managed.name]
    custom_value = "custom-value"
    text = target.read_text(encoding="utf-8").replace(
        f"{managed.name}={current}",
        f"{managed.name}={custom_value}",
    )
    target.write_text(text, encoding="utf-8")

    generate_env(target)
    assert _values(target)[managed.name] == custom_value


def test_force_rotates_managed_keys_only(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    generate_env(target)
    before = _values(target)
    custom_agent = "custom-agent"
    lines = [
        f'APP_USER_AGENT="{custom_agent}"' if line.startswith("APP_USER_AGENT=") else line
        for line in target.read_text(encoding="utf-8").splitlines()
    ]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = generate_env(target, force=True)
    after = _values(target)

    assert result.generated == len(MANAGED_KEYS)
    assert after["APP_USER_AGENT"] == custom_agent
    for managed in MANAGED_KEYS:
        assert after[managed.name] != before[managed.name]


def test_missing_and_blank_keys_are_filled(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    keep_value = "keep-me"
    target.write_text(
        f"{ENV_LANDING_RW_ACCESS_KEY_ID}=\nOPENROUTER_API_KEY={keep_value}\n",
        encoding="utf-8",
    )

    result = generate_env(target)
    values = _values(target)

    assert values[ENV_LANDING_RW_ACCESS_KEY_ID]
    assert values["OPENROUTER_API_KEY"] == keep_value
    assert result.added > 0


def test_placeholder_values_are_replaced(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    placeholder = "replace-me"
    target.write_text(
        f"{ENV_LANDING_RW_ACCESS_KEY_ID}={placeholder}\n",
        encoding="utf-8",
    )

    generate_env(target)
    assert _values(target)[ENV_LANDING_RW_ACCESS_KEY_ID] != placeholder


def test_generated_value_formats(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    generate_env(target)
    values = _values(target)

    for managed in MANAGED_KEYS:
        value = values[managed.name]
        if managed.name.endswith("_ACCESS_KEY_ID"):
            assert ACCESS_KEY_RE.fullmatch(value)
        elif managed.name.endswith("_SECRET_ACCESS_KEY") or managed.name.endswith("_RPC_SECRET"):
            assert HEX64_RE.fullmatch(value)
        else:
            assert len(value) >= 32
            assert not any(character.isspace() for character in value)


def test_parent_directory_and_file_permissions(tmp_path: Path) -> None:
    target = tmp_path / "config" / "canadian-buildings" / ".env"
    generate_env(target)
    assert target.parent.stat().st_mode & 0o777 == 0o700
    assert target.stat().st_mode & 0o777 == 0o600


def test_existing_parent_permissions_are_unchanged(tmp_path: Path) -> None:
    parent = tmp_path / "existing"
    parent.mkdir()
    os.chmod(parent, 0o755)
    generate_env(parent / ".env")
    assert parent.stat().st_mode & 0o777 == 0o755


def test_missing_template_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        generate_env(tmp_path / ".env", template=tmp_path / "missing.example")


def test_env_example_has_blank_placeholders() -> None:
    values = parse_env_text(TEMPLATE_PATH.read_text(encoding="utf-8"))
    for managed in MANAGED_KEYS:
        assert values[managed.name] == ""


def test_managed_keys_match_settings_modules() -> None:
    assert {managed.name for managed in MANAGED_KEYS} == set(RUNTIME_KEY_ENV_NAMES) | set(
        ADMIN_SECRET_ENV_NAMES
    )


def test_generated_env_loads_in_both_settings_models(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    generate_env(target)

    lakehouse = LakehouseSettings.from_env(environ={}, env_file=target)
    admin = AdminSettings.from_env(environ={}, env_file=target)

    assert lakehouse.landing_rw.access_key_id
    assert admin.garage.token.get_secret_value()


@pytest.mark.parametrize("value", ["plain", "a b", "a#b", 'a"b', "a b # c"])
def test_format_value_round_trips_through_the_parser(value: str) -> None:
    assert parse_env_text(f"KEY={_format_value(value)}\n") == {"KEY": value}


def test_main_does_not_print_secret_values(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / ".env"
    assert main(["--env-file", str(target)]) == 0
    captured = capsys.readouterr()
    values = _values(target)
    for managed in MANAGED_KEYS:
        assert values[managed.name] not in captured.out
        assert values[managed.name] not in captured.err


def test_cli_runs_from_repo_root_without_pythonpath(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)

    result = subprocess.run(
        [sys.executable, "-m", "infra.env_gen", "--env-file", str(target)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert target.is_file()
    assert "generated" in result.stdout

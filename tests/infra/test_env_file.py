"""Env-file resolver and parser tests."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from canadian_buildings import env_file
from canadian_buildings.env_file import (
    ENV_FILE_ENV,
    default_env_file,
    default_write_env_file,
    parse_env_text,
    read_env_file,
    resolve_environ,
    sandbox_dummy_value,
)

ACCESS_KEY_RE = re.compile(r"^GK[0-9a-f]{24}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def test_parse_env_text_handles_exports_quotes_and_comments() -> None:
    text = (
        "# comment\n"
        "export FOO=bar\n"
        'QUOTED="a b"\n'
        "SINGLE='c d'\n"
        "INLINE=value # trailing comment\n"
        "EMPTY=\n"
    )
    values = parse_env_text(text)
    assert values == {
        "FOO": "bar",
        "QUOTED": "a b",
        "SINGLE": "c d",
        "INLINE": "value",
        "EMPTY": "",
    }


def test_parse_env_text_strips_comments_after_quoted_values() -> None:
    text = "DOUBLE=\"a b\" # trailing\nSINGLE='c d' # trailing\n"
    assert parse_env_text(text) == {"DOUBLE": "a b", "SINGLE": "c d"}


def test_parse_env_text_unescapes_quoted_quotes() -> None:
    assert parse_env_text('KEY="a\\"b"\n') == {"KEY": 'a"b'}


def test_read_env_file_missing_is_empty(tmp_path: Path) -> None:
    assert read_env_file(tmp_path / "missing.env") == {}


def test_default_env_file_prefers_explicit_override(tmp_path: Path) -> None:
    override = tmp_path / "override.env"
    path = default_env_file(
        {ENV_FILE_ENV: str(override), "XDG_CONFIG_HOME": str(tmp_path / "xdg")},
        repo_root=tmp_path,
    )
    assert path == override


def test_default_env_file_prefers_repo_local_dotenv(tmp_path: Path) -> None:
    repo_env = tmp_path / ".env"
    repo_env.write_text("FOO=bar\n", encoding="utf-8")
    path = default_env_file(
        {"XDG_CONFIG_HOME": str(tmp_path / "xdg")},
        repo_root=tmp_path,
    )
    assert path == repo_env


def test_default_env_file_uses_xdg(tmp_path: Path) -> None:
    path = default_env_file(
        {"XDG_CONFIG_HOME": str(tmp_path / "xdg")},
        repo_root=tmp_path,
    )
    assert path == tmp_path / "xdg" / "canadian-buildings" / ".env"


def test_default_write_env_file_ignores_repo_local_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("FOO=bar\n", encoding="utf-8")
    path = default_write_env_file({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
    assert path == tmp_path / "xdg" / "canadian-buildings" / ".env"


def test_default_write_env_file_prefers_override(tmp_path: Path) -> None:
    override = tmp_path / "override.env"
    path = default_write_env_file({ENV_FILE_ENV: str(override)})
    assert path == override


def test_resolve_environ_explicit_mapping_is_isolated() -> None:
    values = resolve_environ({"FOO": "bar"})
    assert values == {"FOO": "bar"}


def test_resolve_environ_explicit_mapping_merges_explicit_file(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("FOO=file\nBAR=file\n", encoding="utf-8")
    values = resolve_environ({"FOO": "process"}, env_file=path)
    assert values["FOO"] == "process"
    assert values["BAR"] == "file"


def test_resolve_environ_reads_configured_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".env"
    path.write_text("FOO=file\n", encoding="utf-8")
    monkeypatch.setenv(ENV_FILE_ENV, str(path))
    assert resolve_environ()["FOO"] == "file"


def test_resolve_environ_sandbox_defaults_only_apply_implicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ENV_FILE_ENV, raising=False)
    monkeypatch.delenv("SANDBOX_TEST_KEY", raising=False)
    monkeypatch.setattr(env_file, "is_sandbox", lambda: True)

    assert (
        resolve_environ(sandbox_defaults={"SANDBOX_TEST_KEY": "dummy"})["SANDBOX_TEST_KEY"]
        == "dummy"
    )
    assert (
        resolve_environ(
            {"SANDBOX_TEST_KEY": "explicit"},
            sandbox_defaults={"SANDBOX_TEST_KEY": "dummy"},
        )["SANDBOX_TEST_KEY"]
        == "explicit"
    )


def test_sandbox_defaults_do_not_override_process_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SANDBOX_TEST_KEY", "process")
    monkeypatch.delenv(ENV_FILE_ENV, raising=False)
    monkeypatch.setattr(env_file, "is_sandbox", lambda: True)

    values = resolve_environ(sandbox_defaults={"SANDBOX_TEST_KEY": "dummy"})
    assert values["SANDBOX_TEST_KEY"] == "process"


def test_resolve_environ_sandbox_defaults_do_not_override_explicit_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".env"
    path.write_text("SANDBOX_TEST_KEY=explicit\n", encoding="utf-8")
    monkeypatch.setattr(env_file, "is_sandbox", lambda: True)

    values = resolve_environ(
        env_file=path,
        sandbox_defaults={"SANDBOX_TEST_KEY": "dummy"},
    )
    assert values["SANDBOX_TEST_KEY"] == "explicit"


@pytest.mark.parametrize("name", ["LANDING_RW_ACCESS_KEY_ID", "WAREHOUSE_RW_SECRET_ACCESS_KEY"])
def test_sandbox_dummy_value_formats(name: str) -> None:
    value = sandbox_dummy_value(name)
    if name.endswith("_ACCESS_KEY_ID"):
        assert ACCESS_KEY_RE.fullmatch(value)
    else:
        assert HEX64_RE.fullmatch(value)


def test_sandbox_dummy_value_is_deterministic() -> None:
    assert sandbox_dummy_value("GARAGE_RPC_SECRET") == sandbox_dummy_value("GARAGE_RPC_SECRET")

"""Keep infrastructure unit tests away from the developer's real env files."""

from __future__ import annotations

from pathlib import Path

import pytest

from canadian_buildings import env_file


@pytest.fixture(autouse=True)
def _isolate_local_env(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if request.node.get_closest_marker("infra") is not None:
        return
    monkeypatch.setenv(env_file.ENV_FILE_ENV, str(tmp_path / "missing.env"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(env_file, "is_sandbox", lambda: False)

"""Offline assertions for the live-verification Makefile and Infra CI workflow."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any, Final, cast

import yaml

from canadian_buildings.lakehouse.settings import (
    ENV_CATALOG_URI,
    ENV_CATALOG_WAREHOUSE,
    ENV_S3_ENDPOINT,
    ENV_S3_REGION,
    RUNTIME_KEY_ENV_NAMES,
)
from canadian_buildings.streaming.settings import STREAMING_ENV_NAMES
from infra.settings import ADMIN_ENV_NAMES

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
MAKEFILE_PATH: Final = REPO_ROOT / "Makefile"
PYPROJECT_PATH: Final = REPO_ROOT / "pyproject.toml"
WORKFLOW_PATH: Final = REPO_ROOT / ".github" / "workflows" / "infra-ci.yml"

EXPECTED_PATHS: Final = {
    "infra/**",
    "src/canadian_buildings/lakehouse/**",
    "src/canadian_buildings/streaming/**",
    "src/canadian_buildings/env_file.py",
    "ingestion/config/**",
    "tests/infra/**",
    "pyproject.toml",
    "uv.lock",
    "Makefile",
    ".github/workflows/infra-ci.yml",
}
PINNED_ACTION_RE: Final = re.compile(r"^[^@]+@[0-9a-f]{40}(?: # .+)?$")


def _makefile() -> str:
    return MAKEFILE_PATH.read_text(encoding="utf-8")


def _make_var(name: str) -> set[str]:
    match = re.search(rf"^{re.escape(name)} := (.+)$", _makefile(), re.MULTILINE)
    assert match is not None, f"missing Makefile variable: {name}"
    return set(match.group(1).split())


def _target_block(name: str) -> str:
    match = re.search(
        rf"^{re.escape(name)}:[^\n]*\n(?P<recipe>(?:\t.*\n)*)",
        _makefile(),
        re.MULTILINE,
    )
    assert match is not None, f"missing Makefile target: {name}"
    return match.group(0)


def _workflow() -> dict[str, Any]:
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return cast(dict[str, Any], data)


def _triggers(data: dict[str, Any]) -> dict[str, Any]:
    triggers = data.get("on", data.get(cast(Any, True)))
    assert isinstance(triggers, dict)
    return cast(dict[str, Any], triggers)


def _job(data: dict[str, Any]) -> dict[str, Any]:
    jobs = data["jobs"]
    assert isinstance(jobs, dict)
    job = jobs["infra-ci"]
    assert isinstance(job, dict)
    return cast(dict[str, Any], job)


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    steps = job["steps"]
    assert isinstance(steps, list)
    return [cast(dict[str, Any], step) for step in steps]


def _run_text(steps: list[dict[str, Any]]) -> str:
    return "\n".join(str(step.get("run", "")) for step in steps)


def test_verify_infra_target_is_host_only_and_uses_authoritative_env() -> None:
    block = _target_block("verify-infra")

    assert re.search(
        r"^verify-infra: check-infra check-infra-env check-infra-profiles$",
        block,
        re.MULTILINE,
    )
    assert 'CANADIAN_BUILDINGS_ENV_FILE="$(INFRA_ENV_FILE)"' in block
    assert 'uv run --frozen pytest -m "infra and ($(INFRA_VERIFY_EXPR))"' in block
    assert "$(foreach key,$(INFRA_VERIFY_ENV_KEYS),-u $(key))" in block
    assert "env " in block

    phony = re.search(r"^\.PHONY: (.+)$", _makefile(), re.MULTILINE)
    assert phony is not None
    assert "verify-infra" in set(phony.group(1).split())

    verify_raw = _target_block("verify-raw")
    assert "verify-infra" not in verify_raw


def test_verify_infra_maps_profiles_to_live_markers() -> None:
    makefile = _makefile()
    assert "INFRA_PROFILES ?= storage streaming" in makefile
    assert "INFRA_PROFILE_MARKER_storage := infra_storage" in makefile
    assert "INFRA_PROFILE_MARKER_streaming := infra_streaming" in makefile
    assert "INFRA_VERIFY_EXPR = " in makefile


def test_verify_env_keys_cover_admin_runtime_and_streaming_exports() -> None:
    assert _make_var("INFRA_ADMIN_ENV_KEYS") == set(ADMIN_ENV_NAMES)
    assert _make_var("INFRA_RUNTIME_ENV_KEYS") == {
        *RUNTIME_KEY_ENV_NAMES,
        ENV_S3_ENDPOINT,
        ENV_S3_REGION,
        ENV_CATALOG_URI,
        ENV_CATALOG_WAREHOUSE,
    }
    assert _make_var("INFRA_STREAMING_ENV_KEYS") == set(STREAMING_ENV_NAMES)
    assert (
        "INFRA_VERIFY_ENV_KEYS := $(INFRA_ADMIN_ENV_KEYS) "
        "$(INFRA_RUNTIME_ENV_KEYS) $(INFRA_STREAMING_ENV_KEYS)" in _makefile()
    )


def test_help_lists_verify_infra() -> None:
    match = re.search(r"^help:\n(?P<recipe>(?:\t.*\n)+)", _makefile(), re.MULTILINE)
    assert match is not None
    assert "make verify-infra" in match.group("recipe")


def test_pyproject_keeps_infra_out_of_the_offline_gate() -> None:
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    config = data["tool"]["pytest"]["ini_options"]
    assert any(marker.startswith("infra:") for marker in config["markers"])
    assert any(marker.startswith("infra_storage:") for marker in config["markers"])
    assert any(marker.startswith("infra_streaming:") for marker in config["markers"])
    assert "-m 'not infra'" in config["addopts"]


def test_infra_ci_path_filters() -> None:
    triggers = _triggers(_workflow())

    pull_request = triggers["pull_request"]
    assert isinstance(pull_request, dict)
    assert set(pull_request["paths"]) == EXPECTED_PATHS

    push = triggers["push"]
    assert isinstance(push, dict)
    assert push["branches"] == ["main"]
    assert set(push["paths"]) == EXPECTED_PATHS


def test_infra_ci_permissions_timeout_and_concurrency() -> None:
    data = _workflow()
    assert data["permissions"] == {"contents": "read"}

    job = _job(data)
    assert job["runs-on"] == "ubuntu-latest"
    assert isinstance(job["timeout-minutes"], int)
    assert job["timeout-minutes"] > 0

    concurrency = data["concurrency"]
    assert isinstance(concurrency, dict)
    assert "github.event_name == 'pull_request'" in str(concurrency["cancel-in-progress"])


def test_infra_ci_runs_the_live_contract() -> None:
    steps = _steps(_job(_workflow()))
    run_text = _run_text(steps)

    assert "/etc/hosts" in run_text
    assert "s3.local" in run_text
    assert "CANADIAN_BUILDINGS_ENV_FILE=$RUNNER_TEMP/infra.env" in run_text
    assert "$GITHUB_ENV" in run_text
    for command in (
        "make infra-env",
        "make infra-up",
        "make infra-bootstrap",
        "make verify-infra",
    ):
        assert command in run_text


def test_infra_ci_failure_logs_are_isolated() -> None:
    steps = _steps(_job(_workflow()))
    log_steps = [
        step
        for step in steps
        if "failure()" in str(step.get("if", "")) and "docker compose" in str(step.get("run", ""))
    ]
    assert len(log_steps) == 1
    run_text = str(log_steps[0]["run"])

    assert (
        'if [ -n "${CANADIAN_BUILDINGS_ENV_FILE:-}" ] && '
        '[ -f "$CANADIAN_BUILDINGS_ENV_FILE" ]; then'
    ) in run_text
    assert "docker compose" in run_text
    assert "--profile '*'" in run_text
    assert "-f infra/docker-compose.yml" in run_text
    assert '--env-file "$CANADIAN_BUILDINGS_ENV_FILE"' in run_text
    assert "ps" in run_text
    assert "logs --no-color --tail" in run_text
    assert "$RUNNER_TEMP/infra-logs/" in run_text
    assert "docker compose config" not in run_text

    uploads = [
        step for step in steps if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert len(uploads) == 1
    assert uploads[0]["with"]["path"] == "${{ runner.temp }}/infra-logs/"
    assert "infra.env" not in str(uploads[0]["with"]["path"])
    assert PINNED_ACTION_RE.fullmatch(str(uploads[0]["uses"]))


def test_infra_ci_teardown_is_guarded_and_always_runs() -> None:
    steps = _steps(_job(_workflow()))
    teardown = [
        step
        for step in steps
        if "always()" in str(step.get("if", "")) and "make infra-down" in str(step.get("run", ""))
    ]
    assert len(teardown) == 1
    run_text = str(teardown[0]["run"])
    assert (
        'if [ -n "${CANADIAN_BUILDINGS_ENV_FILE:-}" ] && '
        '[ -f "$CANADIAN_BUILDINGS_ENV_FILE" ]; then'
    ) in run_text
    assert "make infra-down" in run_text


def test_infra_ci_actions_are_pinned() -> None:
    for step in _steps(_job(_workflow())):
        uses = step.get("uses")
        if uses is None or str(uses).startswith("./"):
            continue
        assert PINNED_ACTION_RE.fullmatch(str(uses)), uses

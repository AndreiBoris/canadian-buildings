"""Behavioral regression test for the producer import boundary.

Runs the real ``ruff`` against the repository's own ``pyproject.toml`` with no
``--select`` or ``--config`` overrides, so removing ``TID`` from ``select``,
deleting the banned-api entry, or dropping the ``per-file-ignores`` exemption
fails this test.

Lives under ``tests/`` on purpose: ``producer-ci`` only fires on
``producer/**``, so a boundary test in ``producer/tests/`` would never run when
someone edits ``pyproject.toml``.

Uses inline ``--stdin-filename`` probes, so it creates no files and never
imports ``producer``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RULE = "TID251"

BANNED_SNIPPETS = (
    "import producer\n_ = producer\n",
    "from producer.generator import generate\n_ = generate\n",
)

BANNED_PROBES = (
    "src/canadian_buildings/_probe.py",
    "tests/_probe.py",
)

ALLOWED_PROBE = "producer/_probe.py"
ALLOWED_SNIPPET = "from producer.generator import generate\n\n_ = generate\n"


def _check(source: str, probe: str) -> subprocess.CompletedProcess[str]:
    ruff = shutil.which("ruff")
    assert ruff is not None, "ruff must be on PATH inside the locked toolchain"
    return subprocess.run(
        [
            ruff,
            "check",
            "--no-cache",
            "--output-format",
            "concise",
            "--stdin-filename",
            probe,
            "-",
        ],
        cwd=REPO_ROOT,
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


@pytest.mark.parametrize("probe", BANNED_PROBES)
@pytest.mark.parametrize("snippet", BANNED_SNIPPETS)
def test_production_code_cannot_import_producer(probe: str, snippet: str) -> None:
    result = _check(snippet, probe)
    assert result.returncode != 0, f"{probe} should be rejected: {snippet!r}"
    assert RULE in _output(result), _output(result)


def test_producer_code_may_import_producer() -> None:
    result = _check(ALLOWED_SNIPPET, ALLOWED_PROBE)
    assert result.returncode == 0, _output(result)

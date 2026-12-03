"""Regression test: the repository Ruff config bans pytest skip APIs."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BANNED = (
    'import pytest\n\n\ndef test_skip() -> None:\n    pytest.skip("skip")\n',
    'import pytest\n\n\n@pytest.mark.skip(reason="skip")\ndef test_skip() -> None:\n    pass\n',
    (
        'import pytest\n\n\n@pytest.mark.skipif(True, reason="skip")\n'
        "def test_skip() -> None:\n    pass\n"
    ),
)


@pytest.mark.parametrize("source", BANNED, ids=("skip", "mark-skip", "mark-skipif"))
def test_ruff_rejects_pytest_skip_apis(source: str) -> None:
    ruff = shutil.which("ruff")
    assert ruff is not None, "ruff must be on PATH inside the locked toolchain"
    result = subprocess.run(
        [
            ruff,
            "check",
            "--no-cache",
            "--output-format",
            "concise",
            "--stdin-filename",
            "tests/_probe.py",
            "-",
        ],
        cwd=REPO_ROOT,
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "TID251" in output, output

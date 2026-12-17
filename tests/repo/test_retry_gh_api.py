"""Contract tests for the docs-bot gh API retry helper."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HELPER = REPO_ROOT / "development" / "ci" / "retry-gh-api.sh"

_JSON_5XX_STUB = """\
count=$(wc -l < "$GH_CALLS")
if (( count < 3 )); then
  printf '%s\\n' '{"message":"Bad Gateway"}'
  echo "gh: Bad Gateway (HTTP 502)" >&2
  exit 1
fi
printf '%s\\n' '{"html_url":"https://github.com/o/r/pull/1"}'
"""

_NON_JSON_5XX_STUB = """\
count=$(wc -l < "$GH_CALLS")
if (( count < 3 )); then
  printf '%s\\n' '<html>gateway timeout</html>'
  echo "gh: HTTP 502" >&2
  exit 1
fi
printf '%s\\n' '{"html_url":"https://github.com/o/r/pull/1"}'
"""

_ALWAYS_5XX_STUB = """\
printf '%s\\n' '{"message":"Bad Gateway"}'
echo "gh: Bad Gateway (HTTP 502)" >&2
exit 1
"""

_FORBIDDEN_STUB = """\
printf '%s\\n' '{"message":"Resource not accessible by integration"}'
echo "gh: Resource not accessible by integration (HTTP 403)" >&2
exit 1
"""

_SECONDARY_LIMIT_STUB = """\
count=$(wc -l < "$GH_CALLS")
if (( count < 3 )); then
  printf '%s\\n' '{"message":"You have exceeded a secondary rate limit."}'
  echo "gh: You have exceeded a secondary rate limit. (HTTP 403)" >&2
  exit 1
fi
printf '%s\\n' '{"html_url":"https://github.com/o/r/pull/1"}'
"""

_TOO_MANY_REQUESTS_STUB = """\
count=$(wc -l < "$GH_CALLS")
if (( count < 3 )); then
  printf '%s\\n' '{"message":"Too Many Requests"}'
  echo "gh: Too Many Requests (HTTP 429)" >&2
  exit 1
fi
printf '%s\\n' '{"html_url":"https://github.com/o/r/pull/1"}'
"""

_GRAPHQL_TRANSIENT_STUB = """\
count=$(wc -l < "$GH_CALLS")
if (( count < 3 )); then
  echo 'GraphQL: Something went wrong while executing your query.' >&2
  echo 'Please include `4883:22B0B8:147D9F6:3AB809B:6B240773` when reporting this issue.' >&2
  exit 1
fi
printf '%s\\n' '{"html_url":"https://github.com/o/r/pull/1"}'
"""


def _write_executable(path: Path, body: str) -> None:
    path.write_text(f"#!/usr/bin/env bash\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _run_helper(
    tmp_path: Path, stub_body: str
) -> tuple[subprocess.CompletedProcess[str], list[str], list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "gh-calls.log"
    sleeps = tmp_path / "sleep-calls.log"
    _write_executable(
        bin_dir / "gh",
        'printf "%s\\n" "$*" >> "$GH_CALLS"\n' + stub_body,
    )
    _write_executable(
        bin_dir / "sleep",
        'printf "%s\\n" "$1" >> "$SLEEP_CALLS"\n',
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "GH_CALLS": str(calls),
        "SLEEP_CALLS": str(sleeps),
    }
    result = subprocess.run(
        [str(HELPER), "gh", "api", "repos/o/r/pulls/1"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    call_lines = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    sleep_lines = sleeps.read_text(encoding="utf-8").splitlines() if sleeps.exists() else []
    return result, call_lines, sleep_lines


def test_retries_json_5xx_and_discards_failed_stdout(tmp_path: Path) -> None:
    result, calls, sleeps = _run_helper(tmp_path, _JSON_5XX_STUB)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '{"html_url":"https://github.com/o/r/pull/1"}'
    assert len(calls) == 3
    assert sleeps == ["5", "15"]


def test_retries_non_json_5xx_and_discards_failed_stdout(tmp_path: Path) -> None:
    result, calls, sleeps = _run_helper(tmp_path, _NON_JSON_5XX_STUB)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '{"html_url":"https://github.com/o/r/pull/1"}'
    assert len(calls) == 3
    assert sleeps == ["5", "15"]


def test_fails_fast_on_permission_error(tmp_path: Path) -> None:
    result, calls, sleeps = _run_helper(tmp_path, _FORBIDDEN_STUB)
    assert result.returncode != 0
    assert result.stdout == ""
    assert len(calls) == 1
    assert sleeps == []
    assert "403" in result.stderr
    assert "Resource not accessible by integration" in result.stderr


def test_gives_up_after_three_5xx(tmp_path: Path) -> None:
    result, calls, sleeps = _run_helper(tmp_path, _ALWAYS_5XX_STUB)
    assert result.returncode != 0
    assert result.stdout == ""
    assert len(calls) == 3
    assert sleeps == ["5", "15"]
    assert "Bad Gateway" in result.stderr


def test_waits_a_minute_for_secondary_rate_limit(tmp_path: Path) -> None:
    result, calls, sleeps = _run_helper(tmp_path, _SECONDARY_LIMIT_STUB)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '{"html_url":"https://github.com/o/r/pull/1"}'
    assert len(calls) == 3
    assert sleeps == ["60", "60"]


def test_retries_http_429_with_a_minute_wait(tmp_path: Path) -> None:
    result, calls, sleeps = _run_helper(tmp_path, _TOO_MANY_REQUESTS_STUB)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '{"html_url":"https://github.com/o/r/pull/1"}'
    assert len(calls) == 3
    assert sleeps == ["60", "60"]


def test_retries_transient_graphql_error(tmp_path: Path) -> None:
    result, calls, sleeps = _run_helper(tmp_path, _GRAPHQL_TRANSIENT_STUB)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '{"html_url":"https://github.com/o/r/pull/1"}'
    assert len(calls) == 3
    assert sleeps == ["5", "15"]

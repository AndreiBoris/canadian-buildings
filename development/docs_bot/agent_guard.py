"""Fail the docs-bot agent job when the run did not produce a usable report.

OpenCode exits successfully when it hits its step limit: it injects a
"maximum steps" instruction, the model answers with a text summary, and
``.docs-bot/report.md`` may be missing, stale, or only a heading-only skeleton.
The gatekeeper would then report a missing or empty file instead of the real
cause, so this guard runs before packaging and fails the agent job with an
actionable annotation.

The step limit is detected structurally by counting ``step_start`` events
against ``agents.docs-sync.steps`` in ``opencode.json``. The model's final text
marker is only a fallback when the report is missing; a successful run can quote
the prompt's marker sentence, so text alone cannot prove exhaustion.

``agent-output.jsonl`` is a JSON-lines event stream. Tool output is nested under
``{"type": "tool_use", "part": {"type": "tool", ...}}``; scanning that text would
match the marker strings when the agent reads this module or its tests. The
guard skips tool events and scans the remaining event text.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from docs_bot.gatekeeper import REPORT_REL, REQUIRED_REPORT_HEADINGS, is_regular_file

CONFIG_PATH: Final = Path(__file__).with_name("opencode.json")
DECORATION_LINES: Final[frozenset[str]] = frozenset({"---", "***", "___"})
STEP_LIMIT_ERROR: Final = (
    "Docs sync agent hit its step limit; the run is incomplete and "
    f"{REPORT_REL} may be missing or stale. "
    "raise agents.docs-sync.steps in development/docs_bot/opencode.json "
    "or tighten the prompt."
)
EMPTY_REPORT_ERROR: Final = (
    f"Docs sync agent wrote an empty, heading-only, or incomplete {REPORT_REL}; "
    "the run is incomplete. Write the report with findings before finishing."
)

TOOL_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "tool",
        "tool_use",
        "tool_result",
        "tool-result",
        "tool-call",
        "tool_use_error",
        "server_tool_use",
        "mcp_tool_use",
    }
)

STEP_LIMIT_MARKERS: Final[tuple[str, ...]] = (
    "maximum steps for this agent have been reached",
    "maximum number of steps allowed for this task has been reached",
    "critical - maximum steps reached",
)


def _configured_steps(path: Path = CONFIG_PATH) -> int:
    """Read the docs-sync step budget from the OpenCode config."""
    data = json.loads(path.read_text(encoding="utf-8"))
    agents = data.get("agents") if isinstance(data, dict) else None
    docs_sync = agents.get("docs-sync") if isinstance(agents, dict) else None
    steps = docs_sync.get("steps") if isinstance(docs_sync, dict) else None
    if not isinstance(steps, int) or isinstance(steps, bool) or steps <= 0:
        raise ValueError("agents.docs-sync.steps must be a positive integer")
    return steps


def _iter_json_strings(value: object) -> Iterator[str]:
    """Yield strings from a JSON event, skipping tool output subtrees."""
    if isinstance(value, str):
        yield value
        return
    if isinstance(value, dict):
        if value.get("type") in TOOL_EVENT_TYPES:
            return
        for nested in value.values():
            yield from _iter_json_strings(nested)
        return
    if isinstance(value, list):
        for nested in value:
            yield from _iter_json_strings(nested)


def _line_has_marker(line: str) -> bool:
    folded = line.casefold()
    return any(marker in folded for marker in STEP_LIMIT_MARKERS)


def _transcript_has_marker(path: Path) -> bool:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    # Plain-text stderr and truncated JSONL lines still carry
                    # useful diagnostics; scan them rather than dropping them.
                    if _line_has_marker(line):
                        return True
                    continue
                if any(_line_has_marker(text) for text in _iter_json_strings(event)):
                    return True
    except OSError:
        return False
    return False


def _transcript_step_count(path: Path) -> int:
    """Count structural step-start events in the OpenCode transcript."""
    count = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict) and event.get("type") == "step_start":
                    count += 1
    except OSError:
        return 0
    return count


def _report_has_body(report: Path) -> bool:
    """Return True when every required heading has real section content."""
    try:
        text = report.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False

    lines = text.splitlines()
    headings = {line.strip() for line in lines if line.strip() in REQUIRED_REPORT_HEADINGS}
    if not set(REQUIRED_REPORT_HEADINGS).issubset(headings):
        return False

    content_headings: set[str] = set()
    current_heading: str | None = None
    for line in lines:
        stripped = line.strip()
        if stripped in REQUIRED_REPORT_HEADINGS:
            current_heading = stripped
            continue
        if current_heading is None:
            continue
        if not stripped or stripped in DECORATION_LINES or stripped.startswith("<!--"):
            continue
        content_headings.add(current_heading)
    return set(REQUIRED_REPORT_HEADINGS).issubset(content_headings)


def missing_report_error(
    report: Path,
    agent_output: Path,
    agent_stderr: Path | None = None,
    *,
    max_steps: int,
) -> str | None:
    """Return an actionable error when the report is missing or unusable."""
    if _transcript_step_count(agent_output) >= max_steps:
        return STEP_LIMIT_ERROR
    if not report.is_symlink() and is_regular_file(report):
        if not _report_has_body(report):
            return EMPTY_REPORT_ERROR
        return None
    # Without a structural count, the final text is the only step-limit
    # signal. Only trust it when the report is missing: a successful run can
    # quote the prompt's marker sentence.
    if _transcript_has_marker(agent_output) or (
        agent_stderr is not None and _transcript_has_marker(agent_stderr)
    ):
        return STEP_LIMIT_ERROR
    return (
        f"Docs sync agent finished without {REPORT_REL}; inspect "
        "agent-output.jsonl and agent-stderr.log in the docs-bot-worktree artifact."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docs_bot.agent_guard")
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--agent-output", required=True, type=Path)
    parser.add_argument("--agent-stderr", type=Path)
    parser.add_argument(
        "--max-steps",
        type=int,
        help="override agents.docs-sync.steps from opencode.json",
    )
    args = parser.parse_args(argv)

    try:
        max_steps = args.max_steps if args.max_steps is not None else _configured_steps()
    except (OSError, ValueError) as exc:
        print(f"::error::cannot determine docs-sync step budget: {exc}", file=sys.stderr)
        return 1
    if max_steps <= 0:
        parser.error("--max-steps must be positive")

    problem = missing_report_error(
        args.report,
        args.agent_output,
        args.agent_stderr,
        max_steps=max_steps,
    )
    if problem is None:
        return 0
    print(f"::error::{problem}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

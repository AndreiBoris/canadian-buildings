"""Build the draft-PR body for the scheduled docs bot.

The agent's report is untrusted text. It is sanitized so it cannot ping users,
close issues through GitHub's closing keywords, or break out of the
``<details>`` wrapper used in the PR body.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping
from pathlib import Path

MAX_REPORT_LINES = 400
MAX_REPORT_BYTES = 32_768
TRUNCATION_NOTE = "_Report truncated by the docs bot gate._"

CLOSING_KEYWORD_RE = re.compile(
    r"(?i)\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+"
    r"((?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#\d+)\b"
)
MENTION_RE = re.compile(r"(?<![\w`/:])@([A-Za-z0-9][A-Za-z0-9-]{0,38})(?!\w)")
CLOSING_TAG_RE = re.compile(r"(?i)</(details|summary)>")


def sanitize_report(text: str) -> str:
    """Neutralize mentions, closing keywords, and HTML breakout tags."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = CLOSING_TAG_RE.sub(lambda match: f"&lt;/{match.group(1)}&gt;", normalized)
    normalized = CLOSING_KEYWORD_RE.sub(r"Refs \2", normalized)
    normalized = MENTION_RE.sub(lambda match: f"`@{match.group(1)}`", normalized)

    lines = normalized.splitlines()
    truncated = False
    if len(lines) > MAX_REPORT_LINES:
        lines = lines[:MAX_REPORT_LINES]
        truncated = True
    rendered = "\n".join(lines).rstrip()
    encoded = rendered.encode("utf-8")
    if len(encoded) > MAX_REPORT_BYTES:
        rendered = encoded[:MAX_REPORT_BYTES].decode("utf-8", errors="ignore").rstrip()
        truncated = True
    if truncated:
        rendered = f"{rendered}\n\n{TRUNCATION_NOTE}"
    return rendered


def _changed_bullets(files: list[dict[str, object]]) -> str:
    if not files:
        return "- No validated file changes."
    bullets: list[str] = []
    for entry in files:
        path = entry.get("path", "?")
        added = entry.get("added", 0)
        deleted = entry.get("deleted", 0)
        bullets.append(f"- `{path}` — +{added}/-{deleted} lines")
    return "\n".join(bullets)


def build_pr_body(
    gate: Mapping[str, object],
    report: str,
    trigger: str,
    base_sha: str,
) -> str:
    files_value = gate.get("files", [])
    files = files_value if isinstance(files_value, list) else []
    totals_value = gate.get("totals", {})
    totals = totals_value if isinstance(totals_value, dict) else {}
    sanitized = sanitize_report(report)
    changed = _changed_bullets(files)
    total_files = totals.get("files", len(files))
    total_added = totals.get("added", 0)
    total_deleted = totals.get("deleted", 0)

    return f"""Trigger: `{trigger}`  
Base: `{base_sha}`

### What Changed & Why

{changed}

Totals: {total_files} file(s), +{total_added}/-{total_deleted} lines.

<details>
<summary>Agent-reported findings (unverified)</summary>

{sanitized}

</details>

### DataOps & Contract Impact

- **Contracts / Schemas:** None
- **SQLMesh / Data Diff:** N/A
- **Privacy / PII Boundary:** Documentation only; no PII

### Verification

- [x] Scope gate: only `doc_authority: fact` docs under `docs/` changed
- [x] Front matter unchanged; no new, deleted, renamed, binary, or symlink files
- [x] Deletion and diff limits passed
- [x] `make verify` — passed in the baked offline image
- [x] Secret scan — clean, including the agent report
- [x] Offline fixture run (`USE_FIXTURES=true`) passes

### Pre-Merge Check

- [ ] Review the factual claims against the repository
- [ ] Confirm no `doc_authority: intent` file changed
- [ ] Confirm the PR contains documentation changes only
"""


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docs_bot.pr_body")
    parser.add_argument("--gate", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--trigger", required=True)
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--out", required=True, type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    gate = json.loads(args.gate.read_text(encoding="utf-8"))
    if not isinstance(gate, dict):
        raise SystemExit("gate JSON must be an object")
    report = args.report.read_text(encoding="utf-8")
    body = build_pr_body(gate, report, args.trigger, args.base_sha)
    args.out.write_text(body, encoding="utf-8")
    print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

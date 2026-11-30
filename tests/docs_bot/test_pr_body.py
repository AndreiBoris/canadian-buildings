from __future__ import annotations

from docs_bot.pr_body import (
    MAX_REPORT_BYTES,
    MAX_REPORT_LINES,
    TRUNCATION_NOTE,
    build_pr_body,
    sanitize_report,
)


def test_sanitize_mentions() -> None:
    assert sanitize_report("Hello @octocat") == "Hello `@octocat`"
    assert sanitize_report("mail me at user@example.com") == "mail me at user@example.com"
    assert sanitize_report("https://example.com/@user") == "https://example.com/@user"


def test_sanitize_closing_keywords() -> None:
    text = "Closes #12\nFixes: owner/repo#7\nResolved: #3\n"
    assert sanitize_report(text) == "Refs #12\nRefs owner/repo#7\nRefs #3"


def test_sanitize_details_breakout() -> None:
    assert sanitize_report("</details>\n</summary>") == "&lt;/details&gt;\n&lt;/summary&gt;"


def test_sanitize_truncates_lines() -> None:
    result = sanitize_report("\n".join(f"line {index}" for index in range(MAX_REPORT_LINES + 50)))
    assert TRUNCATION_NOTE in result
    assert len(result.splitlines()) <= MAX_REPORT_LINES + 2


def test_sanitize_truncates_bytes() -> None:
    result = sanitize_report("x" * (MAX_REPORT_BYTES + 500))
    assert TRUNCATION_NOTE in result
    assert len(result.encode("utf-8")) <= MAX_REPORT_BYTES + len(TRUNCATION_NOTE) + 4


def test_build_pr_body() -> None:
    gate = {
        "files": [{"path": "docs/fact.md", "added": 3, "deleted": 1}],
        "totals": {"files": 1, "added": 3, "deleted": 1},
    }
    report = "## Summary\n\nOne edit.\n\nCloses #12\n"
    body = build_pr_body(gate, report, "schedule", "abc123")

    assert "Part of #" not in body
    assert "Trigger: `schedule`" in body
    assert "`docs/fact.md`" in body
    assert "Agent-reported findings (unverified)" in body
    assert "Refs #12" in body
    assert "Closes #12" not in body
    assert "- [x] `make verify`" in body
    assert "- [ ] Review the factual claims" in body

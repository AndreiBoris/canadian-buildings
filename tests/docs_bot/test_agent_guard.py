from __future__ import annotations

import json
from pathlib import Path

import pytest
from docs_bot.agent_guard import _configured_steps, main

REPORT = """## Summary

Checked the docs.

## Edits

- None.

## Drift & Out-of-Scope Findings

- None.

## Structure Suggestions

- None.

## Uncertainties

- None.
"""

STEP_LIMIT_TEXT = (
    "!Maximum steps for this agent have been reached, so I cannot make further "
    "tool calls or write `.docs-bot/report.md` in this run."
)


def _write_report(path: Path) -> Path:
    report = path / ".docs-bot" / "report.md"
    report.parent.mkdir(parents=True)
    report.write_text(REPORT, encoding="utf-8")
    return report


def _write_events(path: Path, *events: dict[str, object]) -> Path:
    output = path / "agent-output.jsonl"
    output.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n",
        encoding="utf-8",
    )
    return output


def _run(
    report: Path,
    output: Path,
    stderr: Path | None = None,
    *,
    max_steps: int = 60,
) -> int:
    argv = [
        "--report",
        str(report),
        "--agent-output",
        str(output),
        "--max-steps",
        str(max_steps),
    ]
    if stderr is not None:
        argv.extend(["--agent-stderr", str(stderr)])
    return main(argv)


def _step_events(count: int) -> tuple[dict[str, object], ...]:
    return tuple({"type": "step_start", "part": {}} for _ in range(count))


def test_configured_steps_reads_opencode_config(tmp_path: Path) -> None:
    config = tmp_path / "opencode.json"
    config.write_text(
        '{"agents": {"docs-sync": {"steps": 3}}}',
        encoding="utf-8",
    )

    assert _configured_steps(config) == 3


def test_main_reads_configured_steps(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = _write_report(tmp_path)
    output = _write_events(tmp_path)

    assert main(["--report", str(report), "--agent-output", str(output)]) == 0
    assert capsys.readouterr().err == ""


def test_report_present_is_ok(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = _write_report(tmp_path)
    output = _write_events(tmp_path, {"type": "step_start", "part": {}})

    assert _run(report, output) == 0
    assert capsys.readouterr().err == ""


def test_report_present_ignores_quoted_step_limit_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _write_report(tmp_path)
    output = _write_events(
        tmp_path,
        {"type": "step_start", "part": {}},
        {"type": "text", "part": {"type": "text", "text": STEP_LIMIT_TEXT}},
    )

    assert _run(report, output) == 0
    assert capsys.readouterr().err == ""


def test_step_limit_count_with_report_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _write_report(tmp_path)
    output = _write_events(tmp_path, *_step_events(2))

    assert _run(report, output, max_steps=2) == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "step limit" in err
    assert "may be missing or stale" in err


def test_step_count_below_limit_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = _write_report(tmp_path)
    output = _write_events(tmp_path, *_step_events(1))

    assert _run(report, output, max_steps=2) == 0
    assert capsys.readouterr().err == ""


def test_report_present_ignores_marker_in_tool_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _write_report(tmp_path)
    output = _write_events(
        tmp_path,
        {
            "type": "tool_use",
            "part": {
                "type": "tool",
                "tool": "read",
                "state": {"output": STEP_LIMIT_TEXT},
            },
        },
    )

    assert _run(report, output) == 0
    assert capsys.readouterr().err == ""


def test_empty_report_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = tmp_path / ".docs-bot" / "report.md"
    report.parent.mkdir()
    report.write_text("", encoding="utf-8")
    output = _write_events(tmp_path, {"type": "step_start", "part": {}})

    assert _run(report, output) == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "empty, heading-only, or incomplete" in err


def test_heading_only_report_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / ".docs-bot" / "report.md"
    report.parent.mkdir()
    report.write_text(
        "## Summary\n\n## Edits\n\n## Drift & Out-of-Scope Findings\n\n"
        "## Structure Suggestions\n\n## Uncertainties\n",
        encoding="utf-8",
    )
    output = _write_events(tmp_path, {"type": "step_start", "part": {}})

    assert _run(report, output) == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "empty, heading-only, or incomplete" in err


def test_heading_only_with_separators_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / ".docs-bot" / "report.md"
    report.parent.mkdir()
    report.write_text(
        "## Summary\n\n---\n\n## Edits\n\n---\n\n"
        "## Drift & Out-of-Scope Findings\n\n---\n\n"
        "## Structure Suggestions\n\n---\n\n## Uncertainties\n\n---\n",
        encoding="utf-8",
    )
    output = _write_events(tmp_path, {"type": "step_start", "part": {}})

    assert _run(report, output) == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "empty, heading-only, or incomplete" in err


def test_report_with_only_summary_content_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / ".docs-bot" / "report.md"
    report.parent.mkdir()
    report.write_text(
        "## Summary\n\nChecked the docs.\n\n## Edits\n\n"
        "## Drift & Out-of-Scope Findings\n\n"
        "## Structure Suggestions\n\n## Uncertainties\n",
        encoding="utf-8",
    )
    output = _write_events(tmp_path, {"type": "step_start", "part": {}})

    assert _run(report, output) == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "empty, heading-only, or incomplete" in err


def test_valid_report_starting_with_separator_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report = tmp_path / ".docs-bot" / "report.md"
    report.parent.mkdir()
    report.write_text(
        "---\n\n## Summary\n\nChecked the docs.\n\n---\n\n"
        "## Edits\n\n- None.\n\n"
        "## Drift & Out-of-Scope Findings\n\n- None.\n\n"
        "## Structure Suggestions\n\n- None.\n\n"
        "## Uncertainties\n\n- None.\n",
        encoding="utf-8",
    )
    output = _write_events(tmp_path, {"type": "step_start", "part": {}})

    assert _run(report, output) == 0
    assert capsys.readouterr().err == ""


def test_missing_report_with_final_text_marker_names_step_exhaustion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = _write_events(
        tmp_path,
        {"type": "step_start", "part": {"type": "step-start"}},
        {"type": "text", "part": {"type": "text", "text": STEP_LIMIT_TEXT}},
        {"type": "step_finish", "part": {"type": "step-finish"}},
    )

    assert _run(tmp_path / ".docs-bot" / "report.md", output) == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "step limit" in err
    assert ".docs-bot/report.md" in err


def test_marker_in_tool_output_is_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = _write_events(
        tmp_path,
        {
            "type": "tool_use",
            "part": {
                "type": "tool",
                "tool": "read",
                "state": {"output": STEP_LIMIT_TEXT},
            },
        },
    )

    assert _run(tmp_path / ".docs-bot" / "report.md", output) == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "step limit" not in err
    assert ".docs-bot/report.md" in err


def test_marker_in_nested_tool_event_is_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = _write_events(
        tmp_path,
        {
            "type": "message",
            "part": {"type": "tool", "state": {"output": STEP_LIMIT_TEXT}},
        },
    )

    assert _run(tmp_path / ".docs-bot" / "report.md", output) == 1
    err = capsys.readouterr().err
    assert "step limit" not in err


def test_unparseable_line_is_scanned(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = tmp_path / "agent-output.jsonl"
    output.write_text(STEP_LIMIT_TEXT + "\n", encoding="utf-8")

    assert _run(tmp_path / ".docs-bot" / "report.md", output) == 1
    err = capsys.readouterr().err
    assert "step limit" in err


def test_marker_in_stderr_is_detected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    output = _write_events(tmp_path)
    stderr = tmp_path / "agent-stderr.log"
    stderr.write_text(STEP_LIMIT_TEXT + "\n", encoding="utf-8")

    assert _run(tmp_path / ".docs-bot" / "report.md", output, stderr) == 1
    err = capsys.readouterr().err
    assert "step limit" in err


def test_missing_transcript_is_generic(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path / ".docs-bot" / "report.md", tmp_path / "missing.jsonl") == 1
    err = capsys.readouterr().err
    assert err.startswith("::error::")
    assert "step limit" not in err
    assert ".docs-bot/report.md" in err


def test_report_symlink_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "report-target.md"
    target.write_text(REPORT, encoding="utf-8")
    report = tmp_path / ".docs-bot" / "report.md"
    report.parent.mkdir()
    report.symlink_to(target)
    output = _write_events(tmp_path)

    assert _run(report, output) == 1
    assert "step limit" not in capsys.readouterr().err


def test_report_directory_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = tmp_path / ".docs-bot" / "report.md"
    report.mkdir(parents=True)
    output = _write_events(tmp_path)

    assert _run(report, output) == 1
    assert "step limit" not in capsys.readouterr().err

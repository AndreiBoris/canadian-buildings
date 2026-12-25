from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from docs_bot.gatekeeper import (
    GateError,
    Limits,
    _annotation,
    apply_manifest,
    check_tree,
    main,
)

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


def _git(repo: Path, *args: str) -> None:
    env = os.environ.copy()
    for key in (
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_WORK_TREE",
    ):
        env.pop(key, None)
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _write_base_file(path: Path, text: str) -> None:
    """Write a base fixture file with the mode a normal checkout produces.

    Fixture files must not inherit the caller's umask: ``make pre-pr`` exports
    ``umask 077`` for log privacy, but the gatekeeper requires base docs at
    0644, so a umask-derived 0600 fails only inside pre-pr.
    """
    path.write_text(text, encoding="utf-8")
    path.chmod(0o644)


def _make_base(tmp_path: Path) -> Path:
    base = tmp_path / "base"
    base.mkdir()
    (base / "docs").mkdir()
    (base / "src").mkdir()
    _write_base_file(
        base / "docs" / "fact.md",
        "---\ndoc_authority: fact\n---\n# Fact\n\nVersion 1.\n",
    )
    _write_base_file(
        base / "docs" / "intent.md",
        "---\ndoc_authority: intent\n---\n# Intent\n\nDesign target.\n",
    )
    _write_base_file(
        base / "AGENTS.md",
        "---\ndoc_authority: intent\n---\n# Agents\n",
    )
    _write_base_file(base / "src" / "code.py", "print('x')\n")
    _git(base, "init")
    _git(base, "config", "user.email", "test@example.com")
    _git(base, "config", "user.name", "Test")
    _git(base, "add", ".")
    _git(base, "commit", "-m", "base")
    return base


def _copy_candidate(base: Path, tmp_path: Path) -> Path:
    candidate = tmp_path / "candidate"
    shutil.copytree(base, candidate, ignore=shutil.ignore_patterns(".git"))
    report = candidate / ".docs-bot" / "report.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(REPORT, encoding="utf-8")
    return candidate


def _check(base: Path, candidate: Path, limits: Limits | None = None):
    return check_tree(base, candidate, limits or Limits())


@pytest.fixture
def restrictive_umask() -> Iterator[None]:
    """Run a test under the umask ``make pre-pr`` exports, then restore it."""
    previous = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(previous)


def test_fact_edit_passes_and_applies(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    fact = candidate / "docs" / "fact.md"
    fact.write_text(fact.read_text().replace("Version 1.", "Version 2."))

    result = _check(base, candidate)

    assert result.ok, result.violations
    assert [file.path for file in result.files] == ["docs/fact.md"]
    assert result.files[0].added > 0
    assert result.files[0].deleted > 0

    applied = apply_manifest(base, candidate, result.to_dict())

    assert applied == ["docs/fact.md"]
    assert "Version 2." in (base / "docs" / "fact.md").read_text()
    assert (base / "docs" / "fact.md").stat().st_mode & 0o777 == 0o644


@pytest.mark.usefixtures("restrictive_umask")
def test_fact_edit_passes_under_restrictive_umask(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    fact = candidate / "docs" / "fact.md"
    fact.write_text(
        fact.read_text(encoding="utf-8").replace("Version 1.", "Version 2."),
        encoding="utf-8",
    )

    result = _check(base, candidate)

    assert result.ok, result.violations
    assert [file.path for file in result.files] == ["docs/fact.md"]
    assert stat.S_IMODE((base / "docs" / "fact.md").stat().st_mode) == 0o644


def test_intent_edit_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    intent = candidate / "docs" / "intent.md"
    intent.write_text(intent.read_text() + "\nChanged.\n")

    result = _check(base, candidate)

    assert not result.ok
    assert any("only fact docs may be edited" in violation for violation in result.violations)


def test_code_edit_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / "src" / "code.py").write_text("print('y')\n", encoding="utf-8")

    result = _check(base, candidate)

    assert not result.ok
    assert any("out-of-scope path" in violation for violation in result.violations)


def test_new_file_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / "docs" / "new.md").write_text(
        "---\ndoc_authority: fact\n---\n# New\n",
        encoding="utf-8",
    )

    result = _check(base, candidate)

    assert not result.ok
    assert any("new file" in violation for violation in result.violations)


def test_deleted_file_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / "docs" / "fact.md").unlink()

    result = _check(base, candidate)

    assert not result.ok
    assert any("deleted file" in violation for violation in result.violations)


def test_rename_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / "docs" / "fact.md").rename(candidate / "docs" / "renamed.md")

    result = _check(base, candidate)

    assert not result.ok
    assert any("deleted file" in violation for violation in result.violations)
    assert any("new file" in violation for violation in result.violations)


def test_front_matter_change_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    fact = candidate / "docs" / "fact.md"
    fact.write_text(fact.read_text().replace("doc_authority: fact", "doc_authority: intent"))

    result = _check(base, candidate)

    assert not result.ok
    assert any("doc_authority changed" in violation for violation in result.violations)


def test_front_matter_extra_key_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    fact = candidate / "docs" / "fact.md"
    fact.write_text(
        fact.read_text().replace("doc_authority: fact", "doc_authority: fact\ntitle: x")
    )

    result = _check(base, candidate)

    assert not result.ok
    assert any("front matter changed" in violation for violation in result.violations)


def test_missing_authority_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    _write_base_file(base / "docs" / "plain.md", "# Plain\n\nText.\n")
    _git(base, "add", ".")
    _git(base, "commit", "-m", "plain")
    candidate = _copy_candidate(base, tmp_path)
    plain = candidate / "docs" / "plain.md"
    plain.write_text(plain.read_text() + "\nMore.\n", encoding="utf-8")

    result = _check(base, candidate)

    assert not result.ok
    assert any("doc_authority is missing" in violation for violation in result.violations)


def test_binary_file_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / "docs" / "fact.md").write_bytes(b"\xff\xfe\x00")

    result = _check(base, candidate)

    assert not result.ok
    assert any("binary" in violation for violation in result.violations)


def test_symlink_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    fact = candidate / "docs" / "fact.md"
    fact.unlink()
    os.symlink(candidate / "AGENTS.md", fact)

    result = _check(base, candidate)

    assert not result.ok
    assert any("symlink" in violation for violation in result.violations)


def test_per_file_deletion_limit(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    long_doc = base / "docs" / "long.md"
    _write_base_file(
        long_doc,
        "---\ndoc_authority: fact\n---\n# Long\n\n"
        + "\n".join(f"line {index}" for index in range(100))
        + "\n",
    )
    _git(base, "add", ".")
    _git(base, "commit", "-m", "long")
    candidate = _copy_candidate(base, tmp_path)
    candidate_long = candidate / "docs" / "long.md"
    candidate_long.write_text(
        "---\ndoc_authority: fact\n---\n# Long\n\n"
        + "\n".join(f"line {index}" for index in range(50))
        + "\n",
        encoding="utf-8",
    )

    result = _check(base, candidate)

    assert not result.ok
    assert any("deleted 50 lines" in violation for violation in result.violations)


def test_no_changes_is_ok(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)

    result = _check(base, candidate)

    assert result.ok, result.violations
    assert result.files == []


def test_missing_report_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / ".docs-bot" / "report.md").unlink()

    result = _check(base, candidate)

    assert not result.ok
    assert any("missing or not a regular file" in violation for violation in result.violations)


def test_report_missing_heading_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / ".docs-bot" / "report.md").write_text(
        REPORT.replace("## Edits\n", ""),
        encoding="utf-8",
    )

    result = _check(base, candidate)

    assert not result.ok
    assert any("missing heading" in violation for violation in result.violations)


def test_report_too_large_fails(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    (candidate / ".docs-bot" / "report.md").write_text(
        REPORT + "\n".join(f"line {index}" for index in range(500)),
        encoding="utf-8",
    )

    result = _check(base, candidate)

    assert not result.ok
    assert any("exceeds limit" in violation for violation in result.violations)


def test_nested_docs_bot_dir_is_rejected(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    nested = candidate / "docs" / ".docs-bot" / "foo.md"
    nested.parent.mkdir(parents=True)
    nested.write_text(
        "---\ndoc_authority: fact\n---\n# Nested\n",
        encoding="utf-8",
    )

    result = _check(base, candidate)

    assert not result.ok
    assert any("new file" in violation for violation in result.violations)


def test_docs_bot_symlink_is_rejected(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "report.md").write_text(REPORT, encoding="utf-8")
    shutil.rmtree(candidate / ".docs-bot")
    os.symlink(outside, candidate / ".docs-bot")

    result = _check(base, candidate)

    assert not result.ok
    assert any("symlink" in violation for violation in result.violations)


def test_apply_refuses_failed_manifest(tmp_path: Path) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)

    with pytest.raises(GateError):
        apply_manifest(base, candidate, {"ok": False, "files": []})


def test_annotation_escapes_workflow_command_characters() -> None:
    assert _annotation("a\nb%c\rd") == "a%0Ab%25c%0Dd"


def test_github_annotations_are_emitted_for_violations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    intent = candidate / "docs" / "intent.md"
    intent.write_text(intent.read_text() + "\nChanged.\n", encoding="utf-8")
    gate_json = tmp_path / "gate.json"

    code = main(
        [
            "check",
            "--base",
            str(base),
            "--candidate",
            str(candidate),
            "--json-out",
            str(gate_json),
            "--github-annotations",
        ]
    )

    assert code == 1
    lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
    assert lines
    assert all(line.startswith("::error::") for line in lines)
    assert any("docs/intent.md" in line for line in lines)
    payload = json.loads(gate_json.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert payload["violations"]


def test_default_gatekeeper_output_is_not_github_annotated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base = _make_base(tmp_path)
    candidate = _copy_candidate(base, tmp_path)
    intent = candidate / "docs" / "intent.md"
    intent.write_text(intent.read_text() + "\nChanged.\n", encoding="utf-8")
    gate_json = tmp_path / "gate.json"

    code = main(
        [
            "check",
            "--base",
            str(base),
            "--candidate",
            str(candidate),
            "--json-out",
            str(gate_json),
        ]
    )

    assert code == 1
    err = capsys.readouterr().err
    assert "::error::" not in err
    assert "error: docs/intent.md" in err

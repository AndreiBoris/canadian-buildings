"""Offline checks for attribution sync and documentation links."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from canadian_buildings.config import load_ingestion_config, project_dim_data_sources

REPO_ROOT = Path(__file__).resolve().parents[2]
README = REPO_ROOT / "README.md"
ATTRIBUTION_DOC = REPO_ROOT / "docs" / "attribution.md"
INFRA_README = REPO_ROOT / "infra" / "README.md"
ARCHITECTURE_DOC = REPO_ROOT / "docs" / "architecture.md"
AGENT_SANDBOX_DOC = REPO_ROOT / "docs" / "agent_sandbox.md"
ROADMAP_DOC = REPO_ROOT / "docs" / "roadmap.md"

FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
INLINE_LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\s*\)")
SOURCE_HEADING_RE = re.compile(r"^###\s+([a-z][a-z0-9_]*)\s*$", re.MULTILINE)
ANY_SECTION_HEADING_RE = re.compile(r"^#{1,3}\s+", re.MULTILINE)


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _strip_code(document: str) -> str:
    return INLINE_CODE_RE.sub("", FENCED_CODE_RE.sub("", document))


def _source_sections(document: str) -> tuple[list[str], dict[str, str]]:
    matches = list(SOURCE_HEADING_RE.finditer(document))
    source_ids = [match.group(1) for match in matches]
    sections: dict[str, str] = {}
    for match in matches:
        next_heading = ANY_SECTION_HEADING_RE.search(document, match.end())
        end = next_heading.start() if next_heading is not None else len(document)
        sections[match.group(1)] = document[match.start() : end]
    return source_ids, sections


def _flag(section: str, name: str) -> bool:
    match = re.search(rf"`{re.escape(name)}`\s*:\s*`(true|false)`", section)
    assert match is not None, f"missing `{name}` flag"
    return match.group(1) == "true"


def _relative_links(document: str) -> list[str]:
    links: list[str] = []
    for match in INLINE_LINK_RE.finditer(document):
        target = match.group(1).strip()
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]

        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or target.startswith("#"):
            continue

        path = unquote(parsed.path)
        if path:
            links.append(path)
    return links


def test_attribution_doc_declares_intent_authority() -> None:
    text = ATTRIBUTION_DOC.read_text(encoding="utf-8")
    assert text.startswith("---\ndoc_authority: intent\n---\n")


def test_infra_readme_declares_fact_authority() -> None:
    text = INFRA_README.read_text(encoding="utf-8")
    assert text.startswith("---\ndoc_authority: fact\n---\n")


def test_every_projected_source_is_attributed() -> None:
    document = ATTRIBUTION_DOC.read_text(encoding="utf-8")
    source_ids, sections = _source_sections(document)
    rows = project_dim_data_sources(load_ingestion_config())
    projected = {row.source_id: row for row in rows}

    assert len(source_ids) == len(set(source_ids)), "duplicate source section heading"
    assert set(source_ids) == set(projected), (
        "docs/attribution.md source sections do not match the projected config"
    )

    for source_id, row in projected.items():
        section = sections[source_id]
        normalized_section = _normalize(section)

        assert row.license_id in section
        assert row.license_name in section
        assert row.license_url in section
        assert _normalize(row.attribution_text) in normalized_section
        assert _flag(section, "attribution_required") is row.attribution_required
        assert _flag(section, "indicate_changes_required") is row.indicate_changes_required


def test_source_sections_stop_at_section_boundaries() -> None:
    document = ATTRIBUTION_DOC.read_text(encoding="utf-8")
    _, sections = _source_sections(document)

    for source_id, section in sections.items():
        assert "\n## " not in section, f"{source_id} section swallowed a top-level heading"


@pytest.mark.parametrize(
    "document_path",
    [
        README,
        ATTRIBUTION_DOC,
        INFRA_README,
        ARCHITECTURE_DOC,
        AGENT_SANDBOX_DOC,
        ROADMAP_DOC,
    ],
    ids=[
        "readme",
        "attribution",
        "infra-readme",
        "architecture",
        "agent-sandbox",
        "roadmap",
    ],
)
def test_relative_links_resolve(document_path: Path) -> None:
    document = _strip_code(document_path.read_text(encoding="utf-8"))
    links = _relative_links(document)

    assert links, f"{document_path.name} should link to repository documentation"

    for link in links:
        resolved = (document_path.parent / link).resolve()
        assert resolved.is_relative_to(REPO_ROOT), (
            f"{document_path.name} link escapes the repository: {link}"
        )
        assert resolved.exists(), f"{document_path.name} has a broken relative link: {link}"

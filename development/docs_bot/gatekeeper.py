"""Deterministic gate for the scheduled docs bot.

The gate compares a pristine base checkout with the tree produced by the
OpenCode agent. It is deliberately strict: only existing Markdown files under
``docs/`` whose base front matter declares ``doc_authority: fact`` may change,
the front matter itself is immutable, and additions/deletions/renames are
rejected.

The gate runs from the pristine base checkout *before* any candidate file is
copied in. ``apply`` copies only the validated files afterwards.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import shutil
import stat
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

ALLOWED_EXACT = frozenset({"AGENTS.md", "README.md"})
ALLOWED_PREFIX = "docs/"
REPORT_REL = ".docs-bot/report.md"
REQUIRED_REPORT_HEADINGS = (
    "## Summary",
    "## Edits",
    "## Drift & Out-of-Scope Findings",
    "## Structure Suggestions",
    "## Uncertainties",
)

# Git hooks export repository-local variables. A gatekeeper run from a hook (for
# example, the tests during `make verify`) must still inspect the candidate
# repo, not the repository that launched the hook.
GIT_ENV_DROP = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_WORK_TREE",
)


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in GIT_ENV_DROP:
        env.pop(key, None)
    return env


class GateError(Exception):
    """Raised when the gate cannot run."""


@dataclass(frozen=True)
class Limits:
    max_files: int = 10
    max_added: int = 300
    max_deleted: int = 150
    max_diff: int = 400
    max_report_lines: int = 400
    max_report_bytes: int = 32_768

    @classmethod
    def from_env(cls) -> Limits:
        def read(name: str, default: int) -> int:
            raw = os.environ.get(name, "").strip()
            if not raw:
                return default
            try:
                value = int(raw)
            except ValueError as exc:
                raise GateError(f"{name} must be an integer, got {raw!r}") from exc
            if value < 0:
                raise GateError(f"{name} must be >= 0")
            return value

        return cls(
            max_files=read("DOCS_BOT_MAX_FILES", 10),
            max_added=read("DOCS_BOT_MAX_ADDED", 300),
            max_deleted=read("DOCS_BOT_MAX_DELETED", 150),
            max_diff=read("DOCS_BOT_MAX_DIFF", 400),
            max_report_lines=read("DOCS_BOT_MAX_REPORT_LINES", 400),
            max_report_bytes=read("DOCS_BOT_MAX_REPORT_BYTES", 32_768),
        )


@dataclass(frozen=True)
class FileChange:
    path: str
    status: str
    added: int
    deleted: int
    authority: str


@dataclass
class GateResult:
    base_sha: str
    files: list[FileChange]
    violations: list[str]
    report_path: str = REPORT_REL

    @property
    def ok(self) -> bool:
        return not self.violations

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "base_sha": self.base_sha,
            "files": [asdict(change) for change in self.files],
            "totals": {
                "files": len(self.files),
                "added": sum(change.added for change in self.files),
                "deleted": sum(change.deleted for change in self.files),
            },
            "report_path": self.report_path,
            "violations": self.violations,
        }


def normalize_rel(path: str) -> str | None:
    """Return a normalized POSIX relative path, or None when unsafe."""
    if not path:
        return None
    candidate = PurePosixPath(path)
    if candidate.is_absolute():
        return None
    if any(part == ".." for part in candidate.parts):
        return None
    normalized = str(candidate)
    if normalized in {"", "."}:
        return None
    return normalized


def allowed_path(rel: str) -> bool:
    return rel in ALLOWED_EXACT or rel.startswith(ALLOWED_PREFIX)


def is_regular_file(path: Path) -> bool:
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return False
    return stat.S_ISREG(mode)


def read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _annotation(message: str) -> str:
    """Escape GitHub workflow-command control characters."""
    return message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def split_front_matter(text: str) -> tuple[str | None, str]:
    """Split a leading YAML front-matter block from the document body."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            block = "\n".join(lines[: index + 1])
            body = "\n".join(lines[index + 1 :])
            return block, body
    return None, text


def front_matter_value(block: str | None, key: str) -> str | None:
    if block is None:
        return None
    for line in block.splitlines()[1:-1]:
        if not line.startswith(f"{key}:"):
            continue
        value = line.split(":", 1)[1].strip()
        if len(value) >= 2 and value[0] in {"'", '"'} and value[-1] == value[0]:
            value = value[1:-1]
        else:
            value = value.split("#", 1)[0].strip()
        return value
    return None


def doc_authority(text: str) -> str | None:
    block, _ = split_front_matter(text)
    return front_matter_value(block, "doc_authority")


def count_line_changes(base_text: str, candidate_text: str) -> tuple[int, int]:
    """Approximate added/deleted line counts using a line sequence matcher."""
    base_lines = base_text.splitlines()
    candidate_lines = candidate_text.splitlines()
    added = 0
    deleted = 0
    matcher = difflib.SequenceMatcher(None, base_lines, candidate_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "replace":
            deleted += i2 - i1
            added += j2 - j1
        elif tag == "delete":
            deleted += i2 - i1
        elif tag == "insert":
            added += j2 - j1
    return added, deleted


def get_base_sha(base: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(base), "rev-parse", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
        env=_git_env(),
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def tracked_files(base: Path) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(base), "ls-files", "-z"],
        check=False,
        capture_output=True,
        env=_git_env(),
    )
    if result.returncode != 0:
        raise GateError(f"{base} is not a git checkout")
    return sorted(path for path in result.stdout.decode("utf-8").split("\0") if path)


def check_report(candidate: Path, limits: Limits) -> list[str]:
    violations: list[str] = []
    report_directory = candidate / ".docs-bot"
    if report_directory.is_symlink():
        return [".docs-bot: symlink is not allowed"]
    report = candidate / REPORT_REL
    if report.is_symlink() or not is_regular_file(report):
        return [f"{REPORT_REL}: missing or not a regular file"]
    try:
        raw = report.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [f"{REPORT_REL}: cannot read as UTF-8 ({exc})"]
    if not text.strip():
        violations.append(f"{REPORT_REL}: report is empty")
    if len(raw) > limits.max_report_bytes:
        violations.append(f"{REPORT_REL}: {len(raw)} bytes exceeds limit {limits.max_report_bytes}")
    if len(text.splitlines()) > limits.max_report_lines:
        violations.append(
            f"{REPORT_REL}: {len(text.splitlines())} lines exceeds limit {limits.max_report_lines}"
        )
    for heading in REQUIRED_REPORT_HEADINGS:
        if heading not in text:
            violations.append(f"{REPORT_REL}: missing heading {heading!r}")
    return violations


def check_tree(base: Path, candidate: Path, limits: Limits) -> GateResult:
    if not base.is_dir():
        raise GateError(f"base directory does not exist: {base}")
    if not candidate.is_dir():
        raise GateError(f"candidate directory does not exist: {candidate}")

    base_files = tracked_files(base)
    base_set = set(base_files)
    violations: list[str] = []
    changes: list[FileChange] = []

    for rel in base_files:
        if rel == REPORT_REL or rel.startswith(".docs-bot/"):
            continue
        normalized = normalize_rel(rel)
        if normalized is None:
            violations.append(f"{rel}: unsafe path")
            continue
        base_path = base / normalized
        candidate_path = candidate / normalized

        if candidate_path.is_symlink():
            violations.append(f"{normalized}: symlink is not allowed")
            continue
        if not candidate_path.exists():
            violations.append(f"{normalized}: deleted file is not allowed")
            continue
        if not is_regular_file(base_path) or not is_regular_file(candidate_path):
            violations.append(f"{normalized}: not a regular file")
            continue

        if base_path.read_bytes() == candidate_path.read_bytes():
            continue

        if not allowed_path(normalized):
            violations.append(f"{normalized}: out-of-scope path")
            continue

        try:
            base_text = read_text(base_path)
            candidate_text = read_text(candidate_path)
        except UnicodeDecodeError:
            violations.append(f"{normalized}: binary or non-UTF-8 file")
            continue

        base_block, _ = split_front_matter(base_text)
        candidate_block, _ = split_front_matter(candidate_text)
        base_authority = front_matter_value(base_block, "doc_authority")
        candidate_authority = front_matter_value(candidate_block, "doc_authority")

        if base_authority != "fact":
            violations.append(
                f"{normalized}: base doc_authority is "
                f"{base_authority or 'missing'}; only fact docs may be edited"
            )
            continue
        if candidate_authority != base_authority:
            violations.append(f"{normalized}: doc_authority changed")
            continue
        if base_block != candidate_block:
            violations.append(f"{normalized}: front matter changed")
            continue
        if stat.S_IMODE(os.lstat(base_path).st_mode) != 0o644:
            violations.append(f"{normalized}: base file mode is not 0644")
            continue

        added, deleted = count_line_changes(base_text, candidate_text)
        base_lines = max(len(base_text.splitlines()), 1)
        allowed_deletions = max(20, int(base_lines * 0.4))
        if deleted > allowed_deletions:
            violations.append(
                f"{normalized}: deleted {deleted} lines, limit "
                f"{allowed_deletions} (40% or 20 lines, whichever is larger)"
            )

        changes.append(
            FileChange(
                path=normalized,
                status="M",
                added=added,
                deleted=deleted,
                authority="fact",
            )
        )

    for root, dirs, files in os.walk(candidate, followlinks=False):
        root_path = Path(root)
        for directory in list(dirs):
            directory_path = root_path / directory
            rel = normalize_rel(str(directory_path.relative_to(candidate)))
            if rel in {".git", ".docs-bot"}:
                if directory_path.is_symlink():
                    violations.append(f"{rel}: symlink directory is not allowed")
                dirs.remove(directory)
                continue
            if directory_path.is_symlink():
                violations.append(f"{rel}: symlink directory is not allowed")
                dirs.remove(directory)

        for filename in files:
            file_path = root_path / filename
            rel = normalize_rel(str(file_path.relative_to(candidate)))
            if rel is None:
                violations.append(f"{filename}: unsafe path")
                continue
            if rel == REPORT_REL:
                continue
            if rel.startswith(".docs-bot/"):
                continue
            if file_path.is_symlink():
                violations.append(f"{rel}: symlink is not allowed")
                continue
            if not is_regular_file(file_path):
                violations.append(f"{rel}: special file is not allowed")
                continue
            if rel not in base_set:
                violations.append(f"{rel}: new file is not allowed")

    violations.extend(check_report(candidate, limits))

    total_added = sum(change.added for change in changes)
    total_deleted = sum(change.deleted for change in changes)
    if len(changes) > limits.max_files:
        violations.append(f"too many changed files: {len(changes)} > {limits.max_files}")
    if total_added > limits.max_added:
        violations.append(f"too many added lines: {total_added} > {limits.max_added}")
    if total_deleted > limits.max_deleted:
        violations.append(f"too many deleted lines: {total_deleted} > {limits.max_deleted}")
    if total_added + total_deleted > limits.max_diff:
        violations.append(f"diff too large: {total_added + total_deleted} > {limits.max_diff}")

    return GateResult(
        base_sha=get_base_sha(base),
        files=changes,
        violations=violations,
    )


def apply_manifest(base: Path, candidate: Path, manifest: dict[str, object]) -> list[str]:
    if not manifest.get("ok"):
        raise GateError("refusing to apply a manifest with violations")
    raw_files = manifest.get("files")
    if not isinstance(raw_files, list):
        raise GateError("manifest.files must be a list")

    applied: list[str] = []
    for entry in raw_files:
        if not isinstance(entry, dict):
            raise GateError("manifest.files entries must be objects")
        path = entry.get("path")
        status_value = entry.get("status")
        if not isinstance(path, str) or not isinstance(status_value, str):
            raise GateError("manifest entry is missing path/status")
        if status_value != "M":
            raise GateError(f"{path}: only modifications may be applied")
        normalized = normalize_rel(path)
        if normalized is None:
            raise GateError(f"{path}: unsafe path")
        if not allowed_path(normalized):
            raise GateError(f"{normalized}: out-of-scope path")

        source = candidate / normalized
        destination = base / normalized
        if source.is_symlink() or not is_regular_file(source):
            raise GateError(f"{normalized}: candidate is not a regular file")
        if destination.is_symlink() or not is_regular_file(destination):
            raise GateError(f"{normalized}: destination is not a regular file")

        shutil.copyfile(source, destination)
        os.chmod(destination, 0o644)
        applied.append(normalized)

    return applied


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docs_bot.gatekeeper")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser("check", help="validate a candidate tree")
    check.add_argument("--base", required=True, type=Path)
    check.add_argument("--candidate", required=True, type=Path)
    check.add_argument("--json-out", type=Path)
    check.add_argument(
        "--github-annotations",
        action="store_true",
        help="emit GitHub Actions ::error:: annotations for violations",
    )

    apply_parser = subparsers.add_parser(
        "apply", help="copy the validated files into the base checkout"
    )
    apply_parser.add_argument("--base", required=True, type=Path)
    apply_parser.add_argument("--candidate", required=True, type=Path)
    apply_parser.add_argument("--manifest", required=True, type=Path)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        limits = Limits.from_env()
        if args.command == "check":
            result = check_tree(args.base, args.candidate, limits)
            payload = result.to_dict()
            rendered = json.dumps(payload, indent=2, sort_keys=True)
            print(rendered)
            if args.json_out:
                args.json_out.write_text(rendered + "\n", encoding="utf-8")
            for violation in result.violations:
                prefix = "::error::" if args.github_annotations else "error: "
                print(f"{prefix}{_annotation(violation)}", file=sys.stderr)
            return 0 if result.ok else 1

        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise GateError("manifest must be a JSON object")
        applied = apply_manifest(args.base, args.candidate, manifest)
        for path in applied:
            print(f"applied {path}")
        return 0
    except (GateError, OSError, json.JSONDecodeError) as exc:
        prefix = "::error::" if getattr(args, "github_annotations", False) else "error: "
        print(f"{prefix}{_annotation(str(exc))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

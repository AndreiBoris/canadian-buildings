"""Print a sanitized agent report for the job summary."""

from __future__ import annotations

import argparse
from pathlib import Path

from docs_bot.pr_body import sanitize_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="docs_bot.sanitize_report")
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args(argv)
    print(sanitize_report(args.report.read_text(encoding="utf-8")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

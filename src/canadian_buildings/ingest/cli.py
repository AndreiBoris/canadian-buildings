"""Command-line entrypoint for the shared Track A ingestion runtime.

Exit codes: ``0`` all sources succeeded, ``1`` at least one source failed,
``2`` usage or configuration error. The structured summary is the only thing
written to stdout; diagnostics go to stderr.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime

import httpx

from canadian_buildings.config import IngestionConfig, load_ingestion_config
from canadian_buildings.env_file import resolve_environ
from canadian_buildings.lakehouse.settings import LakehouseSettings

from .adapters import TrackAAdapter
from .errors import IngestError
from .http import HttpClient
from .iceberg_destination import (
    INGEST_NAMESPACE,
    RawIcebergDestination,
    build_raw_iceberg_destination,
    resolve_pipelines_dir,
)
from .landing import LandingCache
from .modes import resolve_data_mode
from .municipal import register_builtin_adapters
from .registry import registered_adapters
from .runner import RunSummary, new_batch_id, run_sources, utcnow
from .statcan import register_statcan_adapters


def build_parser() -> argparse.ArgumentParser:
    """Return the argument parser for ``python -m canadian_buildings.ingest``."""
    parser = argparse.ArgumentParser(
        prog="canadian-buildings-ingest",
        description="Run Track A raw ingestion through the shared dlt runtime.",
    )
    parser.add_argument(
        "--source",
        "-s",
        action="append",
        default=[],
        metavar="SOURCE_ID",
        help="source to run; repeatable, defaults to every registered adapter",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="force fixture mode and skip all upstream HTTP, even if USE_FIXTURES=false",
    )
    parser.add_argument(
        "--pipelines-dir",
        metavar="PATH",
        help="dlt state directory; must live outside the repository",
    )
    parser.add_argument(
        "--namespace",
        default=INGEST_NAMESPACE,
        help=f"raw Iceberg namespace (default: {INGEST_NAMESPACE})",
    )
    parser.add_argument(
        "--list-sources",
        action="store_true",
        help="print registered sources as JSON and exit",
    )
    return parser


def _list_sources(registry: Mapping[str, TrackAAdapter]) -> str:
    return json.dumps(
        {
            "sources": [
                {
                    "source_id": source_id,
                    "table": adapter.spec().table_name,
                    "source_url": adapter.spec().source_url,
                }
                for source_id, adapter in sorted(registry.items())
            ]
        },
        sort_keys=True,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    adapters: Mapping[str, TrackAAdapter] | None = None,
    config: IngestionConfig | None = None,
    settings: LakehouseSettings | None = None,
    destination_factory: Callable[..., RawIcebergDestination] = build_raw_iceberg_destination,
    landing_factory: Callable[..., LandingCache] = LandingCache,
    http_factory: Callable[..., HttpClient] = HttpClient,
    transport: httpx.BaseTransport | None = None,
    now: Callable[[], datetime] | None = None,
    batch_id_factory: Callable[[str], str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run the CLI and return a process exit code.

    Every collaborator is injectable so tests can exercise the real CLI path
    with fake catalog, landing, and transport doubles instead of monkeypatching
    private attributes. Live settings resolve through
    ``LakehouseSettings.from_env(environ=...)``; fixture mode never requires
    ``APP_USER_AGENT`` because no HTTP client is constructed.
    """
    args = build_parser().parse_args(argv)

    # Explicit adapters are a test/embedding seam: never mutate the process
    # registry for them. Built-ins are registered only when the CLI owns the
    # registry, before --list-sources so discovery sees all three cities.
    if args.list_sources and adapters is not None:
        print(_list_sources(adapters))
        return 0

    try:
        resolved_config = config if config is not None else load_ingestion_config()
        if adapters is None:
            register_builtin_adapters(resolved_config)
            register_statcan_adapters(resolved_config)
    except (IngestError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    registry = dict(registered_adapters() if adapters is None else adapters)

    if args.list_sources:
        print(_list_sources(registry))
        return 0

    selected = list(dict.fromkeys(args.source)) if args.source else sorted(registry)
    if not selected:
        print("error: no Track A adapters are registered", file=sys.stderr)
        return 2
    unknown = [source_id for source_id in selected if source_id not in registry]
    if unknown:
        known = ", ".join(sorted(registry)) or "none"
        print(
            f"error: unknown source(s): {', '.join(unknown)}; registered: {known}",
            file=sys.stderr,
        )
        return 2

    try:
        # Resolved inside the guarded block: an unreadable or non-UTF-8 env file
        # must become ``error: ...``/exit 2, not an unhandled traceback.
        # ``--list-sources`` returns above, so it still works with a bad file.
        # The shared hierarchy keeps APP_USER_AGENT, USE_FIXTURES, and
        # CANADIAN_BUILDINGS_PIPELINES_DIR consistent with LakehouseSettings;
        # an explicit mapping stays isolated.
        env = resolve_environ(environ)
        mode = resolve_data_mode(offline=args.offline, environ=env)
        pipelines_dir = resolve_pipelines_dir(args.pipelines_dir, env)
        # Pass the original mapping, not ``env``: handing ``os.environ`` to
        # ``from_env`` short-circuits ``resolve_environ`` and skips
        # CANADIAN_BUILDINGS_ENV_FILE, .env, XDG .env, and sbx dummy defaults.
        resolved_settings = (
            settings if settings is not None else LakehouseSettings.from_env(environ=environ)
        )
    except (IngestError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        summary: RunSummary = run_sources(
            [registry[source_id] for source_id in selected],
            config=resolved_config,
            settings=resolved_settings,
            mode=mode,
            pipelines_dir=pipelines_dir,
            namespace=args.namespace,
            environ=env,
            destination_factory=destination_factory,
            landing_factory=landing_factory,
            http_factory=http_factory,
            transport=transport,
            now=now if now is not None else utcnow,
            batch_id_factory=batch_id_factory if batch_id_factory is not None else new_batch_id,
            sleep=sleep,
        )
    except (IngestError, OSError) as exc:
        # Only run-wide setup failures reach here; per-source failures are in
        # the summary. A missing APP_USER_AGENT is the common case.
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(summary.to_json())
    return 1 if summary.failed else 0

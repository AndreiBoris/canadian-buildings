"""Production ``dlt`` destination that appends raw Arrow batches to Iceberg.

The spike (``tests/infra/dlt_spike_support.py``) proved this shape against
Lakekeeper; this module is the production copy. The spike module stays untouched
because ``src/canadian_buildings`` may not import ``tests`` (enforced by
``tests/repo/test_import_boundaries.py``) and ticket ``#104`` owns repointing it.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, cast

import dlt
import pyarrow as pa
from dlt.common.schema.typing import TTableSchema
from pyiceberg.catalog import Catalog
from pyiceberg.io.pyarrow import schema_to_pyarrow
from pyiceberg.table import Table

from canadian_buildings.lakehouse.clients import get_iceberg_catalog
from canadian_buildings.lakehouse.redaction import redact_secrets
from canadian_buildings.lakehouse.settings import LakehouseSettings

from .adapters import AdapterBatch
from .envelope import ENVELOPE_COLUMNS, EnvelopeContext, apply_envelope
from .errors import DestinationError, IngestConfigError, IngestError

INGEST_NAMESPACE: Final = "ingest_municipal"
PIPELINES_DIR_ENV: Final = "CANADIAN_BUILDINGS_PIPELINES_DIR"
PROJECT_ROOT: Final = Path(__file__).resolve().parents[3]

_DESTINATION_NAME: Final = "lakekeeper_iceberg_raw"
_BATCH_SIZE: Final = 1000


def _to_microsecond_utc(table: pa.Table) -> pa.Table:
    """Narrow every timestamp column to microsecond precision in UTC.

    PyIceberg rejects nanosecond timestamps, and an append whose schema mixes tz
    awareness with the existing table cannot be unioned. ``safe=False`` truncates
    sub-microsecond nanoseconds instead of raising.
    """
    fields: list[pa.Field] = []
    arrays: list[pa.ChunkedArray] = []
    for field_, column in zip(table.schema, table.columns, strict=True):
        if pa.types.is_timestamp(field_.type):
            target = pa.timestamp("us", tz="UTC")
            if field_.type != target:
                column = column.cast(target, safe=False)
            fields.append(pa.field(field_.name, target, nullable=field_.nullable))
        else:
            fields.append(field_)
        arrays.append(column)
    return pa.Table.from_arrays(arrays, schema=pa.schema(fields))


def arrow_from_items(
    items: Sequence[Mapping[str, Any]] | pa.RecordBatch | pa.Table,
) -> pa.Table:
    """Convert one destination batch into an Arrow table with verbatim names.

    ``dlt`` hands a ``pyarrow.RecordBatch`` when the destination declares a
    ``loader_file_format`` and a list of dicts otherwise. Items that disagree on
    column order are rejected: a silent reorder would corrupt a verbatim table.
    """
    if isinstance(items, pa.RecordBatch):
        table = pa.Table.from_batches([items])
    elif isinstance(items, pa.Table):
        table = items
    else:
        if not items:
            raise ValueError("dlt destination received no items")
        names = list(items[0])
        for item in items[1:]:
            if list(item) != names:
                raise ValueError("dlt destination items disagree on column order")
        table = pa.Table.from_pylist([dict(item) for item in items])
    return _to_microsecond_utc(table)


def align_to_schema(arrow: pa.Table, target: pa.Schema) -> pa.Table:
    """Pad missing columns with typed nulls and order columns like the target.

    Raw portal batches can omit a field an earlier batch already wrote, and an
    Iceberg append requires every table column, so sparse batches are padded
    rather than rejected.
    """
    missing = [name for name in target.names if name not in arrow.column_names]
    for name in missing:
        arrow = arrow.append_column(name, pa.nulls(arrow.num_rows, type=target.field(name).type))
    extra = [name for name in arrow.column_names if name not in target.names]
    if extra:
        raise ValueError(f"batch has columns absent from the Iceberg table: {extra}")
    return arrow.select(target.names)


def validate_raw_table(namespace: str, table_name: str) -> str:
    """Return ``namespace.table_name`` after rejecting nested or dotted names.

    dlt's ``table["name"]`` is attacker-adjacent input from an adapter. A dot
    would escape the raw namespace and a ``__`` suffix is dlt's child-table
    marker, so both fail closed instead of creating a rogue table.
    """
    if not namespace.strip() or not table_name.strip():
        raise DestinationError("raw namespace and table name must not be empty")
    if "." in namespace or "." in table_name or "__" in table_name:
        raise DestinationError(f"invalid raw table identifier: {namespace + '.' + table_name!r}")
    return f"{namespace}.{table_name}"


def _evolve_and_append(
    catalog: Catalog,
    namespace: str,
    table_name: str,
    arrow: pa.Table,
) -> None:
    identifier = validate_raw_table(namespace, table_name)
    if not catalog.namespace_exists(namespace):
        catalog.create_namespace(namespace)
    if catalog.table_exists(identifier):
        table: Table = catalog.load_table(identifier)
        existing = set(table.schema().column_names)
        if any(name not in existing for name in arrow.column_names):
            table.update_schema().union_by_name(arrow.schema).commit()
            table.refresh()
    else:
        table = catalog.create_table(identifier, schema=arrow.schema)
    table.append(align_to_schema(arrow, schema_to_pyarrow(table.schema())))


def _sanitized_error(
    exc: Exception,
    settings: LakehouseSettings,
    context: str,
) -> DestinationError:
    """Return a credential-free error for dlt's retry loop and CI logs.

    dlt retries a failing destination five times and prints the last failure, so
    a Lakekeeper or S3 error must never carry a scoped key into those logs.
    """
    detail = redact_secrets(str(exc), settings).strip()
    message = f"{context}: {type(exc).__name__}"
    if detail:
        message = f"{message}: {detail}"
    return DestinationError(message)


@dataclass(frozen=True)
class RawIcebergDestination:
    """A dlt destination plus the catalog instance it writes through.

    ``settings`` is retained so ``write_rows`` can redact unexpected adapter
    failures that never pass through the destination callable. ``write_batch``
    is the underlying dlt callable, exposed so the destination contract can be
    tested without constructing a full pipeline.
    """

    destination: Any
    catalog: Catalog
    namespace: str
    settings: LakehouseSettings
    write_batch: Callable[[list[Any], TTableSchema], None]

    def identifier(self, table_name: str) -> str:
        """Return the fully qualified raw table name for ``table_name``."""
        return f"{self.namespace}.{table_name}"


def _open_catalog(
    settings: LakehouseSettings,
    namespace: str,
    factory: Callable[[LakehouseSettings], Catalog],
) -> Catalog:
    """Open the catalog, raising a sanitized error with no ``__context__``."""
    error: DestinationError | None = None
    try:
        return factory(settings)
    except Exception as exc:
        error = _sanitized_error(
            exc,
            settings,
            f"failed to open the Iceberg catalog for {namespace}",
        )
        del exc
    if error is None:
        raise DestinationError(f"failed to open the Iceberg catalog for {namespace}")
    # Raised outside the ``except`` block: raising inside it would re-attach the
    # original exception as ``__context__`` and keep its traceback locals (which
    # may hold credentials) reachable.
    raise error from None


def build_raw_iceberg_destination(
    settings: LakehouseSettings,
    namespace: str = INGEST_NAMESPACE,
    *,
    catalog_factory: Callable[[LakehouseSettings], Catalog] = get_iceberg_catalog,
) -> RawIcebergDestination:
    """Return a dlt destination that appends Arrow batches to Lakekeeper.

    The target table is derived from ``table["name"]`` rather than hardcoded, so
    an accidental child table fails the identifier guard instead of being
    silently dropped.
    """
    catalog = _open_catalog(settings, namespace, catalog_factory)

    def _destination(items: list[Any], table: TTableSchema) -> None:
        table_name = str(table["name"])
        error: DestinationError | None = None
        try:
            _evolve_and_append(catalog, namespace, table_name, arrow_from_items(items))
        except DestinationError:
            raise
        except Exception as exc:
            error = _sanitized_error(exc, settings, f"failed to append to {namespace}.{table_name}")
            del exc
        if error is not None:
            # Raised outside the ``except`` block: raising inside it would
            # re-attach the raw exception as ``__context__``.
            raise error from None

    # dlt's stub expects the destination callable to carry a ParamSpec for
    # injected config; this destination takes no injected arguments.
    destination: Any = dlt.destination(
        name=_DESTINATION_NAME,
        loader_file_format="parquet",
        batch_size=_BATCH_SIZE,
        naming_convention="direct",
        skip_dlt_columns_and_tables=True,
        max_table_nesting=0,
    )(cast(Any, _destination))

    return RawIcebergDestination(
        destination=destination,
        catalog=catalog,
        namespace=namespace,
        settings=settings,
        write_batch=_destination,
    )


def default_pipelines_dir(environ: Mapping[str, str] | None = None) -> Path:
    """Return the default dlt state directory, outside the repository.

    Override with ``CANADIAN_BUILDINGS_PIPELINES_DIR``; otherwise XDG cache. A
    repo-local path is rejected because dlt state would show up in ``git status``.
    """
    env = os.environ if environ is None else environ
    override = env.get(PIPELINES_DIR_ENV, "").strip()
    if override:
        candidate = Path(override).expanduser()
    else:
        cache_home = env.get("XDG_CACHE_HOME", "").strip()
        home = env.get("HOME", "").strip()
        base = (
            Path(cache_home).expanduser()
            if cache_home
            else Path(home or tempfile.gettempdir()) / ".cache"
        )
        candidate = base / "canadian-buildings" / "dlt-pipelines"
    return _reject_repo_path(candidate.resolve())


def resolve_pipelines_dir(
    value: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Resolve an explicit or default pipelines directory outside the repo."""
    if value is None:
        return default_pipelines_dir(environ)
    return _reject_repo_path(Path(value).expanduser().resolve())


def _reject_repo_path(path: Path) -> Path:
    if path == PROJECT_ROOT or path.is_relative_to(PROJECT_ROOT):
        raise IngestConfigError(
            f"pipelines_dir must live outside the repository to keep git clean: {path}"
        )
    return path


def ensure_dlt_runtime_env(pipelines_dir: Path) -> dict[str, str]:
    """Pin dlt state inside ``pipelines_dir`` and force telemetry off.

    dlt caches the resolved ``RuntimeConfiguration`` (including the telemetry
    flag) on the process-wide run context, so mutating the environment alone is
    not enough: the cached config is reset and any tracker a previous run
    started is stopped.
    """
    _reject_repo_path(pipelines_dir.resolve())
    data_dir = pipelines_dir / ".dlt-data"
    project_dir = pipelines_dir / ".dlt-project"
    data_dir.mkdir(parents=True, exist_ok=True)
    project_dir.mkdir(parents=True, exist_ok=True)
    values = {
        "RUNTIME__DLTHUB_TELEMETRY": "false",
        # The runtime trace pickles destination traceback frame locals, which
        # include the catalog and settings objects holding scoped S3 keys, so a
        # failed load would persist credentials under ``pipelines_dir``. The
        # ``dlt.pipeline`` keyword for this is silently ignored; only the config
        # provider (env) switch is effective.
        "PIPELINES__ENABLE_RUNTIME_TRACE": "false",
        "DLT_DATA_DIR": str(data_dir),
        "DLT_PROJECT_DIR": str(project_dir),
        "DLT_LOCAL_DIR": str(project_dir),
    }
    os.environ.update(values)

    from dlt.common.configuration.container import Container
    from dlt.common.runtime import run_context, telemetry
    from dlt.common.runtime.run_context import PluggableRunContext

    # ``RunContext`` reads the DLT_* directories lazily, but its pluggable
    # wrapper also owns the config providers and the resolved runtime config.
    # Reloading makes a changed ``pipelines_dir`` visible in-process instead of
    # only for a fresh process.
    Container()[PluggableRunContext].reload()
    run_context.active().reset_config()
    telemetry.disable_anon_tracker()
    return values


def _domain_error(exc: BaseException) -> BaseException | None:
    """Return the first source ingest error wrapped by ``dlt``, if any.

    ``PipelineStepFailed`` hides the real failure behind ``.exception`` and, for
    load jobs, an extra ``LoadClientJobRetry``. Walking the chain (cycle-guarded)
    preserves the sanitized message and error type instead of collapsing every
    failure into a generic ``DestinationError``.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (IngestError, DestinationError)):
            return current
        current = getattr(current, "exception", None) or current.__cause__ or current.__context__
    return None


def _leaf_error(exc: BaseException) -> BaseException:
    """Return the innermost wrapped exception (cycle-guarded).

    Adapter failures surface through dlt wrappers such as
    ``ResourceExtractionError``; the leaf is the ``ValueError``/``BadZipFile``/
    ``csv.Error`` an adapter actually raised.
    """
    seen: set[int] = set()
    current: BaseException = exc
    leaf: BaseException = exc
    while id(current) not in seen:
        seen.add(id(current))
        leaf = current
        nested = getattr(current, "exception", None)
        if not isinstance(nested, BaseException):
            nested = current.__cause__ or current.__context__
        if nested is None:
            break
        current = nested
    return leaf


def _clone_error(error: BaseException) -> BaseException:
    """Rebuild a domain error so its traceback starts here, not in dlt."""
    try:
        replacement = type(error)(str(error))
    except Exception:
        replacement = DestinationError(str(error))
    replacement.__context__ = None
    return replacement


@dataclass
class _RowCounter:
    count: int = 0


def _enveloped_rows(
    batches: Iterable[AdapterBatch],
    envelope: EnvelopeContext,
    counter: _RowCounter,
) -> Iterator[dict[str, Any]]:
    for batch in batches:
        if not batch.source_url.strip():
            raise IngestConfigError("adapter batch source_url must not be empty")
        context = replace(envelope, source_url=batch.source_url)
        for row in apply_envelope(batch.rows, context):
            counter.count += 1
            yield row


def write_rows(
    destination: RawIcebergDestination,
    batches: Iterable[AdapterBatch],
    *,
    table_name: str,
    envelope: EnvelopeContext,
    pipelines_dir: Path,
    pipeline_name: str,
) -> int:
    """Append one source's enveloped rows to ``namespace.<table_name>``.

    Returns the number of rows handed to dlt. On failure the pending dlt load
    package is aborted: otherwise the next ``run()`` replays the failed package
    and silently drops the rows passed to it.
    """
    # Fail fast, even on zero rows: a dotted or child name must never reach
    # dlt, extraction, or the retry loop.
    validate_raw_table(destination.namespace, table_name)
    ensure_dlt_runtime_env(pipelines_dir)
    pipeline = dlt.pipeline(
        pipeline_name=pipeline_name,
        destination=destination.destination,
        dataset_name=destination.namespace,
        pipelines_dir=str(pipelines_dir),
    )
    counter = _RowCounter()
    try:
        pipeline.run(
            dlt.resource(
                _enveloped_rows(batches, envelope, counter),
                name=table_name,
                write_disposition="append",
                columns=cast(Any, ENVELOPE_COLUMNS),
            )
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            if pipeline.has_pending_data:
                pipeline.abort_packages()
        domain = _domain_error(exc)
        if domain is not None:
            failure: BaseException | None = _clone_error(domain)
        else:
            leaf = _leaf_error(exc)
            detail = redact_secrets(str(leaf), destination.settings).strip()
            step = getattr(exc, "step", "load")
            message = f"dlt {step} failed for {table_name}: {type(leaf).__name__}"
            if detail:
                message = f"{message}: {detail}"
            failure = DestinationError(message)
        del exc
    else:
        failure = None
    if failure is not None:
        # Outside the ``except`` block so ``__context__`` stays empty and the
        # original exception (and its traceback locals) is unreachable.
        raise failure from None
    return counter.count

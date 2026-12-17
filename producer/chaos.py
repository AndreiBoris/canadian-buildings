"""Offline chaos transforms for synthetic records.

Each transform returns a new list of deep-copied records; the input is never
mutated. Every injected record is re-tagged ``_data_origin = "chaos"`` with a
``_chaos_mode`` marker so downstream consumers can tell synthetic from injected
data.

These are pure data transforms. They do not touch Redpanda, Soda, Marquez,
LanceDB, or OpenLineage — those targets land in Phases 5 and 7.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal

CHAOS_ORIGIN: Final = "chaos"
CHAOS_SOURCE_ID: Final = "chaos_injector"
DEFAULT_INDEX: Final = 0

# Opposite-type sentinels for ``bad_schema``: a number where a string belongs,
# a string where a number belongs.
WRONG_TYPE_SENTINEL: Final = "INVALID_TYPE"
WRONG_NUMBER_SENTINEL: Final = -999

ChaosMode = Literal["duplicate", "late-arriving", "bad-schema"]
MODES: Final[tuple[ChaosMode, ...]] = ("duplicate", "late-arriving", "bad-schema")

Record = dict[str, object]


def _mark(records: list[Record], mode: str, index: int) -> list[Record]:
    records[index]["_data_origin"] = CHAOS_ORIGIN
    records[index]["_source_id"] = CHAOS_SOURCE_ID
    records[index]["_chaos_mode"] = mode
    return records


def _copy(records: list[Record]) -> list[Record]:
    return copy.deepcopy(records)


def _check_index(records: list[Record], index: int) -> None:
    if not records:
        raise ValueError("cannot inject chaos into an empty record list")
    if not 0 <= index < len(records):
        raise ValueError(f"index {index} is out of range for {len(records)} record(s)")


def duplicate(records: list[Record], index: int = DEFAULT_INDEX, copies: int = 1) -> list[Record]:
    """Append ``copies`` duplicates of ``records[index]``, tagged as chaos."""
    _check_index(records, index)
    if copies < 1:
        raise ValueError(f"copies must be at least 1, got {copies}")

    out = _copy(records)
    source = out[index]
    for _ in range(copies):
        out.append(copy.deepcopy(source))
        _mark(out, "duplicate", len(out) - 1)
    return out


def late_arriving(
    records: list[Record],
    index: int = DEFAULT_INDEX,
    delay_seconds: int = 3600,
) -> list[Record]:
    """Shift ``records[index].event_ts`` backward by ``delay_seconds``."""
    _check_index(records, index)
    if delay_seconds < 0:
        raise ValueError(f"delay_seconds must be non-negative, got {delay_seconds}")

    out = _copy(records)
    record = out[index]
    raw = record["event_ts"]
    if not isinstance(raw, str):
        raise TypeError(f"event_ts must be a string, got {type(raw).__name__}")
    event_ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    record["event_ts"] = (
        (event_ts - timedelta(seconds=delay_seconds)).isoformat().replace("+00:00", "Z")
    )
    return _mark(out, "late-arriving", index)


def bad_schema(
    records: list[Record],
    index: int = DEFAULT_INDEX,
    field: str = "sale_price_cad",
) -> list[Record]:
    """Replace ``records[index][field]`` with a value of the opposite type."""
    _check_index(records, index)
    out = _copy(records)
    if field not in out[index]:
        raise KeyError(f"field {field!r} is not present in record {index}")
    current = out[index][field]
    out[index][field] = WRONG_NUMBER_SENTINEL if isinstance(current, str) else WRONG_TYPE_SENTINEL
    return _mark(out, "bad-schema", index)


def apply(
    records: list[Record],
    mode: ChaosMode,
    index: int = DEFAULT_INDEX,
) -> list[Record]:
    """Dispatch to the named chaos transform with default parameters."""
    if mode == "duplicate":
        return duplicate(records, index=index)
    if mode == "late-arriving":
        return late_arriving(records, index=index)
    if mode == "bad-schema":
        return bad_schema(records, index=index)
    raise ValueError(f"unknown chaos mode: {mode!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m producer.chaos",
        description="Apply an offline chaos transform to a JSON record list.",
    )
    parser.add_argument("--input", type=Path, required=True, help="JSON file of records.")
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--index", type=int, default=DEFAULT_INDEX)
    parser.add_argument("--out", type=Path, default=None, help="Write JSON here instead of stdout.")
    args = parser.parse_args(argv)

    loaded = json.loads(args.input.read_text(encoding="utf-8"))
    if not isinstance(loaded, list):
        parser.error("input JSON must be a list of records")
    records: list[Record] = [record for record in loaded if isinstance(record, dict)]
    if len(records) != len(loaded):
        parser.error("every record in the input must be a JSON object")

    try:
        result = apply(records, args.mode, index=args.index)
    except (KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    payload = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.out is None:
        sys.stdout.write(payload)
    else:
        args.out.write_text(payload, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

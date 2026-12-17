"""Deterministic, offline-only synthetic property transactions.

The records are deliberately provisional. They mirror the target
``ingest_transactions.property_transactions`` shape (lifecycle status, nested
grantor/grantee lists, provenance tag) but carry no schema awareness. Phase 2
replaces the internals inside this same boundary.

Standard library only: no network, no DuckDB, no Redpanda.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

DATA_ORIGIN: Final = "synthetic"
SOURCE_ID: Final = "producer_stream"
MIN_COUNT: Final = 1
MAX_COUNT: Final = 1000
DEFAULT_COUNT: Final = 5
DEFAULT_SEED: Final = 42

# Blueprint lifecycle, in order. ``status`` advances monotonically per record.
STATES: Final[tuple[str, ...]] = ("LISTED", "CONDITIONAL", "CLOSED", "REGISTERED")

# Unmistakably fabricated identities. Never real people or companies.
FIRST_NAMES: Final[tuple[str, ...]] = ("Alex", "Jordan", "Riley", "Casey", "Morgan")
LAST_NAMES: Final[tuple[str, ...]] = ("Example", "Sample", "Placeholder", "Fictional")
ENTITY_SUFFIXES: Final[tuple[str, ...]] = ("Holdings Inc.", "Properties Ltd.", "Example Corp.")

EPOCH: Final = datetime(2026, 1, 1, tzinfo=UTC)


def _person(rng: random.Random) -> dict[str, object]:
    return {"name": f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}", "ownership_pct": 100.0}


def _grantor(rng: random.Random) -> dict[str, object]:
    if rng.random() < 0.5:
        return {
            "name": f"{rng.choice(LAST_NAMES)} {rng.choice(ENTITY_SUFFIXES)}",
            "ownership_pct": 100.0,
        }
    return _person(rng)


def _grantee(rng: random.Random) -> dict[str, object]:
    first = rng.choice(FIRST_NAMES)
    last = rng.choice(LAST_NAMES)
    return {
        "name": f"{first} {last}",
        "ownership_pct": 100.0,
        "email": f"{first.lower()}.{last.lower()}@example.invalid",
    }


def _sale_price(rng: random.Random) -> int:
    # Rounded to the nearest thousand so the value reads like a real listing.
    return rng.randrange(150_000, 1_500_000, 1_000)


def generate(count: int = DEFAULT_COUNT, seed: int = DEFAULT_SEED) -> list[dict[str, object]]:
    """Return ``count`` deterministic synthetic transactions for ``seed``.

    The same ``(count, seed)`` pair always yields byte-identical records.
    """
    if not MIN_COUNT <= count <= MAX_COUNT:
        raise ValueError(f"count must be between {MIN_COUNT} and {MAX_COUNT}, got {count}")

    rng = random.Random(seed)
    batch_id = f"batch-{seed:08x}-{count:04d}"
    records: list[dict[str, object]] = []
    for index in range(count):
        event_ts = EPOCH + timedelta(hours=rng.randrange(0, 24 * 90))
        records.append(
            {
                "transaction_id": f"tx-{seed:08x}-{index:04d}",
                "odb_id": f"{rng.getrandbits(128):032x}",
                "owner_id": f"owner-{seed:08x}-{index:04d}",
                "status": STATES[index % len(STATES)],
                "sale_price_cad": _sale_price(rng),
                "event_ts": event_ts.isoformat().replace("+00:00", "Z"),
                "grantors": [_grantor(rng)],
                "grantees": [_grantee(rng)],
                "encumbrances": [],
                "deed_covenants_or_notes": None,
                "_data_origin": DATA_ORIGIN,
                "_source_id": SOURCE_ID,
                "_batch_id": batch_id,
            }
        )
    return records


def to_json(records: list[dict[str, object]]) -> str:
    """Serialize ``records`` to stable, pretty-printed JSON."""
    return json.dumps(records, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m producer",
        description="Emit deterministic synthetic property transactions (offline only).",
    )
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write JSON here instead of stdout.",
    )
    args = parser.parse_args(argv)

    try:
        records = generate(count=args.count, seed=args.seed)
    except ValueError as exc:
        parser.error(str(exc))

    payload = to_json(records)
    if args.out is None:
        sys.stdout.write(payload)
    else:
        args.out.write_text(payload, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

---
doc_authority: intent
---

# `producer/` — Isolated Synthetic-Data Boundary

This directory holds synthetic-data generation and chaos injection. It is
deliberately fenced off from the production pipeline so fabricated records can
never leak into ingestion, transformation, or serving code.

## The boundary rule

Production code must not import `producer`.

- The import graph is enforced by `tests/repo/test_import_boundaries.py`, which
  parses every first-party module and fails on any import of `producer` from
  outside `producer/`.
- Ruff `TID251` is reserved for global API bans such as `pytest.skip`; it has
  no per-file exemptions, so the skip ban applies inside `producer/` too.
- The required `quality-gate` check runs that test through `make test` on every
  pull request, so the guard is protected even though `producer/` changes are
  path-filtered.

Data flows out of this boundary through files or a broker, never through a
Python import from the pipeline.

## What is here today (Phase 2)

- `generator.py` — stdlib-only, deterministic synthetic `property_transactions`
  records. Core v1 shape: `transaction_id`, `owner_id`, lifecycle `status`,
  nested `grantors`/`grantees` (grantees carry a fabricated `email`),
  `_data_origin: "synthetic"`, and a mode-scoped `_source_id`:
  `producer_stream` for stdout/stream and `producer_backfill` for backfill.
  The lifecycle and party relationship is provisional: the real Phase 2 state
  machine will emit `grantees: []` for `LISTED` records.
- `chaos.py` — offline transforms `duplicate`, `late-arriving`, `bad-schema`.
  Injected records are tagged `_data_origin: "chaos"`,
  `_source_id: "chaos_injector"`, and `_chaos_mode`. `duplicate` keeps the
  original `transaction_id` so dedup and idempotent `MERGE` logic is actually
  exercised; `bad-schema` replaces a field with a value of the opposite type
  (`INVALID_TYPE` for numbers, `-999` for strings).
- `backfill.py` — deterministic Zstd Parquet writer with an explicit typed
  Arrow schema. Empty `encumbrances`, null `deed_covenants_or_notes`, and the
  optional `_chaos_mode` column are never written as `pa.null()` or
  `list<null>`. Writes are atomic: a temporary file in the destination
  directory is renamed into place only after a successful write.
- `stream.py` — loopback-only `confluent-kafka` publisher. Records are keyed by
  `transaction_id` and serialized as UTF-8 JSON. Delivery callbacks and
  `flush() == 0` are both checked.
- `cli.py` — the `python -m producer` mode dispatcher. `producer.generator`
  remains a working entry point that delegates to it.
- `tests/` — hermetic unit tests run by `make test-producer`; the backfill
  Parquet contract check lives in `tests/contracts/` and runs under
  `make verify`.

## Usage

```bash
# Default stdout mode: unchanged pretty JSON array.
python -m producer --count 5 --seed 42
python -m producer --count 5 --seed 42 --out /tmp/opencode/transactions.json

# Backfill: required --output, deterministic Zstd Parquet.
python -m producer --mode backfill --output /tmp/opencode/transactions.parquet \
  --count 1000 --seed 42

# Stream: loopback Redpanda, keyed UTF-8 JSON ticks.
python -m producer --mode stream --count 5 --rate 5 --seed 42
python -m producer --mode stream --broker 127.0.0.1:19092 \
  --topic property_transactions --count 5 --rate 5

# Chaos injection in the new modes.
python -m producer --mode stream --count 2 --chaos duplicate
python -m producer --mode backfill --output /tmp/opencode/chaos.parquet \
  --count 1 --chaos bad-schema

# Standalone chaos transform for stdout records.
python -m producer.chaos --input /tmp/opencode/transactions.json \
  --mode bad-schema --index 0 --out /tmp/opencode/chaos.json

make test-producer
```

All commands are offline except `--mode stream`, which connects only to a
loopback broker. `--count` accepts 1–1000; the default is 5 and the default seed
is 42.

### Modes and defaults

| Flag | Modes | Default | Notes |
| --- | --- | --- | --- |
| `--mode` | all | `stdout` | `stdout`, `backfill`, or `stream` |
| `--out` | stdout | none | Write the JSON array to a file instead of stdout |
| `--output` | backfill | required | Zstd Parquet destination; overwritten atomically |
| `--broker` | stream | `STREAMING_KAFKA_BOOTSTRAP_SERVERS` or `127.0.0.1:19092` | Comma-separated loopback `host:port` list only |
| `--topic` | stream | `property_transactions` | Kafka topic name |
| `--rate` | stream | `5.0` | Records per second; paced with an injectable sleep |
| `--chaos` | backfill, stream | none | `duplicate`, `late-arriving`, or `bad-schema` |
| `--chaos-index` | backfill, stream | `0` | Record index passed to the chaos transform |

The producer does not load `.env` files. Export
`STREAMING_KAFKA_BOOTSTRAP_SERVERS` in the shell or pass `--broker` explicitly.
Non-loopback brokers, URL schemes, credentials, paths, queries, and fragments
are rejected before a producer is constructed. Only `bootstrap.servers` is
configured; the local broker is unauthenticated and no credential is read or
printed.

### Chaos behavior

- `--mode stream`: all three transforms publish. `duplicate` emits extra
  messages with the same `transaction_id`; `late-arriving` shifts `event_ts`;
  `bad-schema` emits a wrong-typed value for the consumer/DLQ to catch.
- `--mode backfill`: `duplicate` and `late-arriving` work on any batch.
  `bad-schema` mutates `sale_price_cad` by default, so it works when the column
  has a uniform type (for example `--count 1`). A mixed-type multi-row batch
  cannot be represented as one Parquet column and exits `2` without writing a
  file. Use `--count 1` for the supported backfill bad-schema case.
- Untouched rows keep the mode source ID; only chaos-mutated rows are tagged
  `_source_id: "chaos_injector"`.

### Exit codes and output

- `0` — success.
- `1` — delivery or output I/O failure (Kafka callback/flush, unwritable path).
- `2` — usage or validation error (bad count, broker, topic, rate, chaos index,
  or an unrepresentable backfill batch).

Backfill and stream print one compact JSON summary to stdout containing only
counts, mode, source ID, and the output/broker/topic/rate. They never print
records, names, emails, or owner IDs. Expected failures print a single
`error: ...` line to stderr with no traceback. Stdout mode keeps its existing
pretty JSON array output and prints no summary.

## What is deliberately absent

- The Track B consumer and Iceberg DLQ writer (ticket `#103`).
- Live Redpanda publish/consume tests (ticket `#104`).
- `--time-scale 60x` burn-in mode (Phase 7).
- `chaos.py` targets against Soda, Marquez, LanceDB, or OpenLineage erasure
  (Phases 5 and 7).

When the Track B consumer lands, it reads both the Redpanda stream and the
backfill Parquet and routes both through the shared validation gateway; the
producer boundary and CI do not change.

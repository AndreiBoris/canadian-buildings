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

## What is here today (Phase 0)

- `generator.py` — stdlib-only, deterministic synthetic `property_transactions`
  records. Core v1 shape: `transaction_id`, `owner_id`, lifecycle `status`,
  nested `grantors`/`grantees` (grantees carry a fabricated `email`),
  `_data_origin: "synthetic"`, and `_source_id: "producer_stream"`. The
  lifecycle and party relationship is provisional: the real Phase 2 state
  machine will emit `grantees: []` for `LISTED` records.
- `chaos.py` — offline transforms `duplicate`, `late-arriving`, `bad-schema`.
  Injected records are tagged `_data_origin: "chaos"`,
  `_source_id: "chaos_injector"`, and `_chaos_mode`. `duplicate` keeps the
  original `transaction_id` so dedup and idempotent `MERGE` logic is actually
  exercised; `bad-schema` replaces a field with a value of the opposite type
  (`INVALID_TYPE` for numbers, `-999` for strings).
- `tests/` — unit tests for both, run by `make test-producer`.

## Usage

```bash
python -m producer --count 5 --seed 42 --out /tmp/opencode/transactions.json
python -m producer.chaos --input /tmp/opencode/transactions.json \
  --mode bad-schema --index 0 --out /tmp/opencode/chaos.json
make test-producer
```

All commands are offline. `--count` accepts 1–1000; the default is 5.

## What is deliberately absent

- Real `property_transactions` streaming or backfill (Phase 2).
- Redpanda publishing and the Track B consumer/DLQ writes (Phase 2).
- `chaos.py` targets against Soda, Marquez, LanceDB, or OpenLineage erasure
  (Phases 5 and 7).

When Phase 2 lands, the generator internals are replaced inside this same
boundary; the fence and CI do not change.

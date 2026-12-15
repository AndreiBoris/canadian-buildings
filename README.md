# Canadian Buildings

A local-first DataOps platform for Canadian building footprints, municipal
building permits, and synthetic property transactions. The repository is being
built in phases: the Phase 0 source contracts, synthetic fixtures, sandbox
toolchain, and documentation are implemented; the full data platform described
in [docs/architecture.md](docs/architecture.md) is target design.

## North Star

A zoomable, privacy-safe interactive map of building footprints and permit
activity across Canadian municipalities, with a time slider for scrubbing
forward and backward through construction and redevelopment history. It is
backed by de-identified, time-interval-modeled core tables and a semantic/MCP
layer that supports safe LLM-driven area and timeline exploration.

The North Star is a target product, not a current feature. Phase 0 provides the
contracts, fixtures, and development environment that later phases build on.

## Three-plane architecture

The target system is organized as three intersecting planes rather than a
left-to-right pipeline. The same split is used by the project board's **Plane**
field; `Repo / Infra` is a cross-cutting work area, not a fourth plane.

| Plane | What it owns | Current footprint (Phase 0–1) |
| --- | --- | --- |
| **Data & Compute Plane** | Where bytes land, transform, and get indexed: open lakehouse storage, ephemeral embedded compute, and vector serving. | Validated source config and synthetic fixtures; the local Garage, Postgres 18, and Lakekeeper stack under `infra/`; runtime lakehouse clients under `src/canadian_buildings/lakehouse/`; offline and live verification. Compute and vector services are not implemented. |
| **Control & Contract Plane** | Where changes are gated before production: producer-aware data contracts, AST-aware CI/CD, and virtual data environments. | Pydantic-backed ingestion config, generated JSON Schemas, offline contract tests, and the sandbox quality gate. |
| **Observability & Governance Spine** | Where runtime state, blast radius, tag-driven privacy, and cost are tracked: OpenLineage, drift monitors, and FinOps telemetry. | The zero-real-PII policy and fixture guards. Lineage, runtime checks, and FinOps are future work. |

The full target diagram, entity sketch, and schema boundaries live in
[docs/architecture.md](docs/architecture.md).

## Current phase status

**Phase 0 — Repo Hygiene, City Discovery & Dev Bootstrap** is complete:

- repository hygiene: `.gitignore` data rules, `.env.example`, secret scanning,
  branch-name hooks, and ticket/PR templates;
- validated ingestion config for StatCan ODB/ODA and the Toronto, Brampton, and
  Kitchener permit feeds;
- generated JSON Schemas under `contracts/` and the `dim_data_sources`
  projection;
- 100% synthetic offline fixtures and strict `USE_FIXTURES` handling;
- the isolated `producer/` synthetic transaction generator and the
  `property_transactions` v1 contract;
- the `/opt/venv` sandbox toolchain and the CI quality gate.

**Phase 1 — Storage & Catalog Foundation** is complete. The local Garage,
Postgres 18, and Lakekeeper Compose stack is implemented under `infra/`; Garage
layout, buckets, scoped S3 keys, and the `landing` TTL are bootstrapped with
`make infra-bootstrap-garage`. Lakekeeper server initialization and the
`warehouse` catalog registration are handled by `make infra-bootstrap-lakekeeper`
(or `make infra-bootstrap` for both, in order). Runtime lakehouse clients and
live PyIceberg/DuckDB verification are implemented under
`src/canadian_buildings/lakehouse/` and `tests/infra/live/`. See
[infra/README.md](infra/README.md) and [docs/roadmap.md](docs/roadmap.md).

## Quickstart

Prerequisites: Docker, the `sbx` CLI, and a clone of this repository. Run the
first three commands on the host (`make sbx-new` builds and opens the sandbox),
then run `make verify` inside the sandbox.

```bash
make lock      # host: resolve pyproject.toml into uv.lock
make hooks     # host: install branch-name hooks for all worktrees
make sbx-new   # host: build/recreate the sandbox from the lockfile
make verify    # sandbox: stale guard, secrets, lint, typecheck, tests
```

After the first build, `make sbx` re-attaches to the existing sandbox. Running
`make verify` from the host delegates into the sandbox and fails closed when the
sandbox is missing. The full sandbox workflow, rebuild rules, and Make targets
are in [docs/agent_sandbox.md](docs/agent_sandbox.md).

For the local infrastructure stack, run `make host-venv` on the host and follow
[infra/README.md](infra/README.md). `make verify-infra` is host-only and must not
run inside `sbx`.

## One lockfile, two environments

`pyproject.toml` is the dependency input. `make lock` resolves it into
`uv.lock` on the host in a pinned, unprivileged `uv` container. Both
environments install from that one lockfile:

- **Host `.venv`** — `make host-venv` runs `uv sync --frozen` on the host. Use
  it for `infra/` bootstraps, `make verify-infra`, and future runtime services.
- **Sandbox `/opt/venv`** — `make sbx-new` builds the sandbox image and installs
  the locked dependency set into an immutable `/opt/venv`. Use it for offline
  `make verify`, lint, typecheck, and tests.

`sbx` is a temporary development harness slated for extraction into a separate
repository. Do not expand it to run runtime infrastructure; the storage and
catalog stack runs from the host `.venv`.

There are no runtime installs. The sandbox network is allow-listed, so `pip
install`, `uv add`, `uv sync`, and similar commands fail closed. To change
dependencies: edit `pyproject.toml`, run `make lock`, review the `uv.lock` diff,
then run `make sbx` to rebuild and re-attach, and `make host-venv` on the host
to refresh `.venv`.

## Offline fixture mode

`USE_FIXTURES=true` selects the committed synthetic fixtures instead of live
sources; it is the default in [.env.example](.env.example). The helper
`canadian_buildings.config.use_fixtures()` parses the flag strictly and rejects
ambiguous values, while `fixture_specs()` maps every enabled source in the
ingestion config to a committed fixture.

The fixture set includes:

- StatCan ODB and ODA fixtures under `tests/fixtures/statcan/`;
- Toronto, Brampton, and Kitchener permit fixtures under
  `tests/fixtures/municipal/`;
- the Track B synthetic transaction stream at
  `tests/fixtures/transactions/property_transactions.jsonl`, with its contract
  at [contracts/property_transactions.schema.json](contracts/property_transactions.schema.json)
  and generator at [producer/README.md](producer/README.md).

CI runs with synthetic fixtures and no external network calls. The `--offline`
CLI flag is **not implemented yet**; it lands in Phase 2 with the ingestion
adapters. Fixture details and the synthetic policy are documented in
[tests/fixtures/README.md](tests/fixtures/README.md).

## Zero-real-PII guarantee

This repository and its fixtures contain **no raw municipal or federal records
and no real personal data**. Committed fixtures are 100% synthetic: fabricated
addresses (`123 FAKE ST`), postal codes (`X0X 0X0`), names, permit identifiers,
and Lake Ontario coordinates. The committed data and documentation contain only
public source metadata, aggregate counts, schema field names, and licence text.

Raw data files are blocked by `.gitignore`, and
`tests/ingest/test_offline_fixtures.py` enforces synthetic-only fixture content.
The production PII redaction wall is a Phase 5 target, but the no-real-PII-in-Git
rule applies now.

## Licence and attribution

Federal ODB and ODA data are published by Statistics Canada under the **Open
Government Licence – Canada**. Municipal permit data is published under the
Open Government Licence – Toronto, Creative Commons Attribution 4.0
International (CC BY 4.0) for Brampton, and the Open Government Licence – The
Corporation of the City of Kitchener v1.0.

The exact attribution strings, licence URLs, and change-indication requirements
are in [docs/attribution.md](docs/attribution.md). The same fields are carried
in the `dim_data_sources` contract so downstream marts, maps, and BI can render
the required credits.

## Repository layout

| Path | Purpose |
| --- | --- |
| `src/canadian_buildings/` | Python package: config models, loaders, projection, fixture discovery, and transaction contracts. |
| `src/canadian_buildings/lakehouse/` | Runtime lakehouse settings, S3/Iceberg/DuckDB clients, and credential redaction. Production code must not import `infra/`. |
| `ingestion/config/` | Validated YAML source config: `http_defaults.yaml`, `federal_sources.yaml`, and `cities.yaml`. |
| `contracts/` | Generated JSON Schemas for ingestion config, `dim_data_sources`, and `property_transactions`. |
| `producer/` | Isolated synthetic `property_transactions` generator and chaos transforms. Production code must not import it. |
| `infra/` | Admin-only local Phase 1 infrastructure: Compose stack, settings, secret generation, bootstraps, and runbook. Production code must not import it. |
| `tests/` | pytest suite, including offline contract, fixture, repo-guard, and documentation tests. |
| `tests/fixtures/` | Small, plain-text, 100% synthetic fixtures for offline CI. |
| `docs/` | Architecture, source profiles, sandbox/CI operations, attribution, and workflow docs. |
| `development/` | Sandbox kit, CI gate, and docs-bot tooling. |
| `.github/` | Workflows and issue/PR templates. |
| `.githooks/` | Versioned branch-name and pre-commit hooks. |
| `Makefile` | Lock, host-venv, infra-env, sandbox, quality-gate, contract, and producer targets. |
| `pyproject.toml`, `uv.lock` | Dependency input and the single resolved lockfile. |

Future `sqlmesh/`, `orchestration/`, and `rag_eval/` directories are
intentionally absent until their phases add real content.

## Where to go next

- Target architecture and data boundaries: [docs/architecture.md](docs/architecture.md)
- Phased build plan and cross-phase rules: [docs/roadmap.md](docs/roadmap.md)
- Sandbox and dependency workflow: [docs/agent_sandbox.md](docs/agent_sandbox.md)
- Local infrastructure runbook: [infra/README.md](infra/README.md)
- CI and the quality gate: [docs/ci.md](docs/ci.md)
- Repository setup and docs-bot fork guide: [docs/setup.md](docs/setup.md)
- StatCan source profile: [docs/data-sources/statcan.md](docs/data-sources/statcan.md)
- Municipal source profiles: [docs/data-sources/municipal.md](docs/data-sources/municipal.md)
- Licence and attribution reference: [docs/attribution.md](docs/attribution.md)
- Agent context and constraints: [AGENTS.md](AGENTS.md)
- Ticket and PR formats: [docs/tickets.md](docs/tickets.md), [docs/pull-requests.md](docs/pull-requests.md)

## Development workflow

Run `make hooks` once per clone. Before committing, run `make verify`; the
pre-commit hook also scans the staged payload for secrets. Do not commit raw
data, local databases, storage volumes, or real personal data. Branch names,
ticket bodies, and pull requests follow the formats in
[docs/branches.md](docs/branches.md), [docs/tickets.md](docs/tickets.md), and
[docs/pull-requests.md](docs/pull-requests.md).

# Canadian Buildings

**Start here:** Read the summary and status, then run the [Quickstart](#quickstart).

## What this is

Canadian building, address, and permit data is published piecemeal by Statistics
Canada and municipalities in different schemas and licences. This repository
builds a local-first DataOps platform that turns those public sources plus a
synthetic property-transactions stream into a privacy-safe, time-aware dataset
for maps and analysis. The long-term product is a zoomable map with a time slider,
backed by de-identified core tables and a semantic/MCP layer. Today the repo ships
validated source config and generated JSON Schemas, synthetic-only fixtures, an
isolated transaction generator, a fail-closed offline quality gate, the local
Garage/Postgres/Lakekeeper storage stack and Redpanda streaming stack with
runtime clients and live tests, and the source ingest adapters with the
transactions consumer; transformations, orchestration, and the map are not built
yet.

## Implemented vs. target design

| Shipped on `main` | Target design (not built) |
| --- | --- |
| **Contracts:** validated ODB/ODA + Toronto/Brampton/Kitchener [config](ingestion/config/), Pydantic [models](src/canadian_buildings/config/models.py), generated [schemas](contracts/), `dim_data_sources` [projection](src/canadian_buildings/config/projection.py), [contract gateway/DLQ](src/canadian_buildings/contracts/), [contract tests](tests/contracts/test_data_sources_contract.py). | **Contracts:** AST-aware CI/CD and virtual data environments. |
| **Synthetic data:** [fixtures](tests/fixtures/README.md), strict `USE_FIXTURES` [loader](src/canadian_buildings/config/fixtures.py), [synthetic guard](tests/ingest/test_offline_fixtures.py), isolated [producer](producer/README.md), v1 [contract](contracts/property_transactions.schema.json). **Ingestion:** live [dlt/StatCan/municipal adapters](src/canadian_buildings/ingest/), the Redpanda [transactions consumer](src/canadian_buildings/ingest/transactions/), and Iceberg DLQ routing. | **Ingestion:** Dagster-scheduled runs and cloud deployment. |
| **Storage:** Garage/Postgres 18/Lakekeeper [runbook](infra/README.md), scoped keys/TTL [Makefile](Makefile), [clients](src/canadian_buildings/lakehouse/clients.py), live [PyIceberg/DuckDB tests](tests/infra/live/). | **Transformation:** SQLMesh transformation layers on DuckDB, analytical Iceberg tables, and vector serving. |
| **Guardrails:** [.gitignore](.gitignore), [.env.example](.env.example), [branch hooks](.githooks/pre-commit), [ticket format](docs/tickets.md), [PR template](.github/PULL_REQUEST_TEMPLATE.md), [sandbox toolchain](docs/agent_sandbox.md), [secret scanning/CI](docs/ci.md), [zero-PII guard](tests/ingest/test_offline_fixtures.py). | **Orchestration and serving:** Dagster, OpenLineage/Marquez, drift monitors, Soda/erasure/FinOps, LanceDB/Boring Semantic Layer (BSL), time-slider map. |

Target design and phase plan: [docs/architecture.md](docs/architecture.md) and
[docs/roadmap.md](docs/roadmap.md).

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

Local infrastructure runs from the host `.venv`: add `127.0.0.1 s3.local` to
`/etc/hosts`, run `make host-venv`, then follow [infra/README.md](infra/README.md)
through `make infra-env`, `make infra-up`, `make infra-bootstrap`, and
`make verify-infra`. `make infra-bootstrap-garage` covers the layout, buckets,
scoped keys, and the `landing` TTL; `make infra-bootstrap-lakekeeper` initializes
the server and registers the `warehouse` catalog; `make infra-bootstrap` runs the
selected profile's bootstraps in order: Garage and Lakekeeper for `storage`, then
Redpanda for `streaming`. `make verify-infra` is host-only and must not run inside
`sbx`.

## What this build demonstrates

- **Contract-first config with generated schemas.** The ingestion config is
  Pydantic-validated, the committed JSON Schemas are generated from those models,
  and a test fails when either side drifts:
  [config models](src/canadian_buildings/config/models.py),
  [schema exporter](src/canadian_buildings/config/schema_export.py),
  [contracts/](contracts/),
  [contract tests](tests/contracts/test_data_sources_contract.py).
- **Fail-closed CI and sandbox.** `make verify` runs inside the sandbox, refuses a
  missing or stale image, and CI runs the same baked toolchain with `--network
  none`; skip APIs and cross-boundary imports are banned by tests:
  [Makefile](Makefile), [quality-gate.yml](.github/workflows/quality-gate.yml),
  [CI contract](docs/ci.md),
  [fail-closed tests](tests/repo/test_fail_closed_tests.py),
  [import-boundary test](tests/repo/test_import_boundaries.py).
- **Synthetic-only fixtures.** Every enabled source has a committed fixture, and a
  guard rejects non-synthetic emails, phone numbers, postal codes, and
  non-synthetic names: [fixture policy](tests/fixtures/README.md),
  [fixture guard](tests/ingest/test_offline_fixtures.py),
  [strict loader](src/canadian_buildings/config/fixtures.py),
  [.env.example](.env.example).
- **Stacked branches and worktrees.** One stack per worktree, branch names
  enforced locally and in CI, and stacked PRs use `Part of`/`Base` until the final
  PR closes the ticket: [agent workflow](AGENTS.md),
  [branch rules](docs/branches.md), [stacked PRs](docs/pull-requests.md),
  [pre-commit hook](.githooks/pre-commit),
  [branch-name CI](.github/workflows/branch-name.yml).

## Target design

The North Star is a target product, not a current feature: a zoomable,
privacy-safe interactive map of building footprints and permit activity across
Canadian municipalities, with a time slider for scrubbing forward and backward
through construction and redevelopment history. It is backed by de-identified,
time-interval-modeled core tables and a semantic/MCP layer that supports safe
LLM-driven area and timeline exploration.

The target system is organized as three intersecting planes rather than a
left-to-right pipeline; the same split is used by the project board's **Plane**
field, and `Repo / Infra` is cross-cutting, not a fourth plane. See
[docs/architecture.md](docs/architecture.md) and
[docs/roadmap.md](docs/roadmap.md).

## One lockfile, two environments

`pyproject.toml` is the dependency input. `make lock` resolves it into `uv.lock`
on the host in a pinned, unprivileged `uv` container. Both environments install
from that one lockfile:

- **Host `.venv`** — `make host-venv` runs `uv sync --frozen` on the host. Use it
  for `infra/` bootstraps, `make verify-infra`, and future runtime services.
- **Sandbox `/opt/venv`** — `make sbx-new` builds the sandbox image and installs
  the locked dependency set into an immutable `/opt/venv`. Use it for offline
  `make verify`, lint, typecheck, and tests.

`sbx` is a temporary development harness slated for extraction into a separate
repository. Do not expand it to run runtime infrastructure; the storage and
catalog stack runs from the host `.venv`.

There are no runtime installs. The sandbox network is allow-listed, so `pip
install`, `uv add`, `uv sync`, and similar commands fail closed. To change
dependencies: edit `pyproject.toml`, run `make lock`, review the `uv.lock` diff,
then run `make sbx` to rebuild and re-attach, and `make host-venv` on the host to
refresh `.venv`.

## Synthetic data and privacy

### Offline fixture mode

`USE_FIXTURES=true` selects the committed synthetic fixtures instead of live
sources; it is the default in [.env.example](.env.example). The helper
`canadian_buildings.config.use_fixtures()` parses the flag strictly and rejects
ambiguous values, while `fixture_specs()` maps every enabled source in the
ingestion config to a committed fixture.

The fixture set covers StatCan ODB and ODA, the Toronto, Brampton, and Kitchener
permit feeds, and the synthetic transaction stream. Layout, formats, and
synthetic policy are in [tests/fixtures/README.md](tests/fixtures/README.md); the
transaction contract is
[contracts/property_transactions.schema.json](contracts/property_transactions.schema.json)
and the generator is [producer/README.md](producer/README.md).

CI runs with synthetic fixtures and no external network calls. The `--offline`
CLI flag forces fixture mode and overrides `USE_FIXTURES=false`, so a live
configuration cannot reach the network in an offline run.

### Zero-real-PII guarantee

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

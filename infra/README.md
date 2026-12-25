---
doc_authority: fact
---

# Local Infrastructure

This directory defines the local-only Phase 1 storage/catalog and Phase 2
streaming stack. It is not a production deployment template. Runtime consumers
use [`src/canadian_buildings/lakehouse/`](../src/canadian_buildings/lakehouse/settings.py)
and [`src/canadian_buildings/streaming/settings.py`](../src/canadian_buildings/streaming/settings.py);
everything here is admin-only. The target system boundary is in
[`docs/architecture.md`](../docs/architecture.md), and the phase plan is in
[`docs/roadmap.md`](../docs/roadmap.md).

## Services and endpoints

| Service | Loopback endpoint | Notes |
| --- | --- | --- |
| Garage S3 | `127.0.0.1:3900` | Local object store; bootstrap with `make infra-bootstrap-garage`. |
| Garage admin | `127.0.0.1:3903` | Requires `GARAGE_ADMIN_TOKEN`; not for general use. |
| Postgres 18 | `127.0.0.1:5432` | Shared metadata DB with per-service owner roles. |
| Lakekeeper | `127.0.0.1:8181` | Iceberg REST catalog; local `allowall` auth; bootstrap with `make infra-bootstrap-lakekeeper`. |
| Lakekeeper migrate | none | One-shot; exits after migrations. |
| Redpanda | `127.0.0.1:19092` | Local Kafka broker for the transaction stream; bootstrap with `make infra-bootstrap INFRA_PROFILES=streaming`. |

All host ports are bound to `127.0.0.1`. The `s3.local` name is a Compose
network alias; add `127.0.0.1 s3.local` to `/etc/hosts` for host-side S3 access.
The Garage bootstrap uses the loopback endpoint, while the Lakekeeper bootstrap
only sends `http://s3.local:3900` as the warehouse profile for Lakekeeper to
resolve inside Compose. Neither bootstrap requires the host `/etc/hosts` entry,
but host-side clients and `make verify-infra` do.

Lakekeeper runs with `LAKEKEEPER__AUTHZ_BACKEND: allowall`. That is a local
development choice only. Keep `8181` on loopback, never put a reverse proxy in
front of it, and replace `allowall` with OIDC plus OpenFGA or Cedar before any
shared or production use.

## Compose profiles

`infra/docker-compose.yml` assigns every service to one logical profile:

| Profile | Services |
| --- | --- |
| `storage` | `garage`, `postgres`, `lakekeeper-migrate`, `lakekeeper` |
| `streaming` | `redpanda` |

`INFRA_PROFILES` is a space-separated selection and defaults to
`storage streaming`. `SERVICES` is an optional space-separated subset used by
`infra-up` and `infra-logs` only. `infra-bootstrap`, `verify-infra`, and
`infra-reset` are profile-scoped and ignore `SERVICES`:

```bash
make infra-up INFRA_PROFILES=storage
make infra-up INFRA_PROFILES=streaming SERVICES=redpanda
make infra-logs INFRA_PROFILES=streaming SERVICES=redpanda
make infra-bootstrap INFRA_PROFILES=streaming
make verify-infra INFRA_PROFILES=streaming
```

Empty or unknown `INFRA_PROFILES` values fail closed before Compose starts.
`infra-down` always removes containers from every profile and keeps named
volumes. `infra-reset` validates `INFRA_PROFILES`, removes every profile's
volumes, and recreates only the selected profiles.

## Prerequisites

- Docker with Compose v2.
- `127.0.0.1 s3.local` in `/etc/hosts` for host-side S3 clients and live tests.
- A host `.venv` created from the lockfile with `make host-venv`.
- A shared env file. `make infra-env` creates or fills it; it is not a
  repo-local `.env` by default.
- Infra targets are host-only; run them outside the `sbx` sandbox.

## Postgres 18 layout and roles

Postgres runs as `postgres:18.7-alpine` with the named volume
`postgres-data` mounted at `/var/lib/postgresql`. The init script at
`infra/postgres/10-create-databases.sh` creates one non-superuser `OWNER` role
per service database:

| Database | Owner role |
| --- | --- |
| `catalog_db` | `lakekeeper` |
| `dagster_db` | `dagster` |
| `marquez_db` | `marquez` |

The script also revokes `PUBLIC` access to each database and installs the
catalog extensions (`uuid-ossp`, `pgcrypto`, `pg_trgm`, `btree_gin`,
`btree_gist`). The explicit `OWNER` roles keep Postgres 15+ public-schema
permissions working for Lakekeeper and the later Dagster and Marquez services.

Postgres only runs the init script when the data volume is empty. A password
change on an existing volume therefore needs an in-place `ALTER ROLE` (or
`\password`) and a consumer restart; `make infra-env INFRA_ENV_ARGS=--force`
alone does not update an initialized database.

## Cold start

Run these commands on the host, in order. The default `INFRA_PROFILES` starts
the full storage and streaming stack:

```bash
make host-venv
grep -qE '^[[:space:]]*127\.0\.0\.1[[:space:]]+s3\.local([[:space:]]|$)' /etc/hosts \
  || echo "127.0.0.1 s3.local" | sudo tee -a /etc/hosts
make infra-env
make infra-up
make infra-bootstrap
make verify-infra
```

Storage-only and streaming-only are the same sequence with a narrowed profile:

```bash
make infra-up INFRA_PROFILES=storage
make infra-bootstrap INFRA_PROFILES=storage
make verify-infra INFRA_PROFILES=storage

make infra-up INFRA_PROFILES=streaming
make infra-bootstrap INFRA_PROFILES=streaming
make verify-infra INFRA_PROFILES=streaming
```

Expected: Garage, Postgres, and Lakekeeper become healthy; the
`lakekeeper-migrate` container exits 0 after applying migrations; the Garage
bootstrap assigns the single-node layout, creates `landing`, `warehouse`, and
`serving`, imports the three scoped runtime keys, and installs the 30-day
`landing` TTL. The Lakekeeper bootstrap then initializes the server and
registers an active `warehouse` catalog using the static `warehouse_rw` key
with STS and remote signing disabled. The Redpanda bootstrap creates or verifies
`property_transactions` with one partition and replication factor one. All
bootstraps are safe to rerun and become zero-mutation no-ops once converged.

`make infra-bootstrap` deliberately does not start Compose; `make infra-up`
does. `make verify-infra` is the live test tier and must run on the host, not
inside `sbx`. Streaming-only verification does not require the `s3.local`
`/etc/hosts` entry.

## Clean reset

Run these commands on the host, in order:

```bash
make infra-reset
make infra-bootstrap
make verify-infra
```

`make infra-reset` runs `docker compose --profile '*' down -v` and then
`docker compose up -d --wait` for the selected `INFRA_PROFILES`, so the stack is
back up before the bootstrap runs. It is destructive: it removes every
profile's named volumes, including the Redpanda data volume; Lakekeeper state
lives in `catalog_db`. It does not touch the `sbx` sandbox volume or repository
files.

## Lifecycle commands

| Command | Where | Effect |
| --- | --- | --- |
| `make host-venv` | host | `uv sync --frozen` creates or refreshes the host `.venv` from `uv.lock`. |
| `make infra-env` | host | Merge-only generation of missing managed secrets in the shared env file. |
| `make infra-env INFRA_ENV_ARGS=--force` | host | Rotates every managed secret; not idempotent. |
| `make infra-up` | host | Starts the selected `INFRA_PROFILES` (optionally narrowed by `SERVICES`); waits for health. |
| `make infra-down` | host | Stops containers from every profile and keeps named volumes. |
| `make infra-reset` | host | Removes every profile's named volumes, then recreates the selected `INFRA_PROFILES`; destructive. |
| `make infra-logs` | host | Follows logs for `INFRA_PROFILES`; narrow with `SERVICES=garage`, `SERVICES=postgres`, or `SERVICES=redpanda`. |
| `make infra-bootstrap-garage` | host | Converges Garage layout, buckets, scoped keys, and `landing` lifecycle. |
| `make infra-bootstrap-lakekeeper` | host | Bootstraps Lakekeeper and reconciles the `warehouse` catalog. |
| `make infra-bootstrap` | host | Runs the selected profile bootstraps in order; does not start Compose. |
| `make verify` | `sbx` | Offline quality gate, including `tests/infra/` with `-m 'not infra'`. |
| `make verify-infra` | host | Live profile-scoped `@pytest.mark.infra` tests against the local stack. |

## Manual verification

With the stack up and bootstrapped:

```bash
curl -sf http://127.0.0.1:8181/health
curl -sf http://127.0.0.1:8181/management/v1/info
curl -sf http://127.0.0.1:8181/management/v1/warehouse
curl -sf "http://127.0.0.1:8181/catalog/v1/config?warehouse=warehouse"
make infra-logs SERVICES=postgres
```

`/management/v1/info` reports `"bootstrapped": true`. The warehouse list
contains an active `warehouse` entry whose `storage-profile` has `flavor:
"s3-compat"`, `endpoint: "http://s3.local:3900"`, `region: "garage"`,
`path-style-access: true`, `sts-enabled: false`, and
`remote-signing-enabled: false`. The catalog config response has no
remote-signing `sign` endpoint; static credentials mean no vended credentials
are returned on table loads.

For streaming, inspect the canonical topic without writing to it. Run `rpk`
inside the container so a clean host does not need the Redpanda CLI installed:

```bash
docker compose --profile streaming \
  --env-file "${CANADIAN_BUILDINGS_ENV_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/canadian-buildings/.env}" \
  -f infra/docker-compose.yml exec redpanda \
  rpk topic list --brokers redpanda:9092
docker compose --profile streaming \
  --env-file "${CANADIAN_BUILDINGS_ENV_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/canadian-buildings/.env}" \
  -f infra/docker-compose.yml exec redpanda \
  rpk topic describe property_transactions --brokers redpanda:9092
```

Expected: `property_transactions` exists with one partition and replication
factor one. The live smoke test uses a separate ephemeral probe topic and never
produces dummy rows into `property_transactions`.

To inspect Garage directly, load the shared env file in a subshell and use the
Admin API:

```bash
(
  set -a
  . "${CANADIAN_BUILDINGS_ENV_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/canadian-buildings/.env}"
  set +a
  curl -sf -H "Authorization: Bearer $GARAGE_ADMIN_TOKEN" \
    http://127.0.0.1:3903/v2/GetClusterHealth
  curl -sf -H "Authorization: Bearer $GARAGE_ADMIN_TOKEN" \
    "http://127.0.0.1:3903/v2/GetBucketInfo?globalAlias=landing"
  curl -sf -H "Authorization: Bearer $GARAGE_ADMIN_TOKEN" \
    http://127.0.0.1:3903/v2/ListKeys
)
```

Expected: `GetClusterHealth` reports `healthy` with partition quorum;
`landing` has one 30-day expiration rule and `warehouse`/`serving` have none;
`ListKeys` contains exactly the three runtime keys and no `bootstrap_lifecycle`.

## Environment precedence

The host bootstrap and Compose path and the runtime client path resolve env
files differently on purpose.

**Host bootstrap and Compose (`make infra-*`, `make verify-infra`):**

1. `ENV_FILE`, when explicitly set.
2. `CANADIAN_BUILDINGS_ENV_FILE`.
3. `${XDG_CONFIG_HOME:-$HOME/.config}/canadian-buildings/.env`.

A repo-local `.env` is deliberately not selected for infra targets. The Makefile
unsets exported copies of the managed admin and runtime keys before invoking
Compose or the live suite, so the shared env file is authoritative. Direct
`docker compose` commands still give exported shell values precedence; use the
same explicit `--env-file` or unset stale exports first.

**Python settings resolver (`LakehouseSettings.from_env`, `AdminSettings.from_env`, `StreamingSettings.from_env`):**

1. An explicit `environ` mapping wins, with an explicit `env_file` filling gaps.
2. Otherwise, the process environment wins over `CANADIAN_BUILDINGS_ENV_FILE`.
3. Without an explicit env file, a repo-local `.env` is read before the XDG
   file.
4. Inside `sbx` with implicit loading, the process environment is filled with
   deterministic dummy values for every managed admin and runtime secret; real
   repo-local or XDG infra env files are not read. An explicit
   `CANADIAN_BUILDINGS_ENV_FILE` or `env_file` still wins.

`STREAMING_KAFKA_BOOTSTRAP_SERVERS` and `STREAMING_CONSUMER_GROUP` are
non-secret defaults, not managed secrets. `make infra-env` appends them from
`.env.example` when missing but never generates or rotates them. Blank values
fall back to `127.0.0.1:19092` and `canadian-buildings-transactions`.
Updating `.env.example` does not rewrite an already-pinned value in an existing
env file; edit or remove the key to adopt a new default.

`make infra-env` is merge-only: existing non-placeholder values are preserved,
missing template keys are appended, and the file is written atomically with
mode `0600`. `--force` rotates every managed secret. The default write path is
the shared XDG file; writing inside a worktree prints a warning because
`make secrets` will scan it.

## Bootstrap contract and idempotency

- **Garage** (`infra/bootstrap_garage.py`, Admin API on `127.0.0.1:3903`):
  assigns the single-node layout, creates the canonical `landing`,
  `warehouse`, and `serving` buckets, imports the three bucket-scoped runtime
  keys, and installs the 30-day `landing` lifecycle rule. `warehouse` and
  `serving` have no bucket-level TTL.
- **Lakekeeper** (`infra/bootstrap_lakekeeper.py`, management API on
  `127.0.0.1:8181`): initializes the server when needed and registers or
  reconciles the active `warehouse` catalog. The storage profile uses
  `http://s3.local:3900`, `path-style-access: true`, region `garage`,
  `sts-enabled: false`, `remote-signing-enabled: false`, and no `key-prefix`.
  The credential is the static `warehouse_rw` key.
- **Redpanda** (`infra/bootstrap_redpanda.py`, Kafka admin API on
  `127.0.0.1:19092`): creates or verifies the canonical `property_transactions`
  topic with one partition and replication factor one. Existing topics with
  different metadata fail closed instead of being repartitioned. The bootstrap
  is a zero-mutation no-op once converged and prints a secret-free single-line
  summary.
- All bootstraps are safe to rerun and become zero-mutation no-ops once
  converged. They print secret-free summaries and never write secrets to disk.
- S3 bucket versioning is not enabled. Iceberg snapshots provide table
  versioning; the `landing` bucket is intentionally ephemeral.

## Rotation and recovery

### Runtime key rotation and `sync_credential`

Normal `make infra-bootstrap` reruns never call the Lakekeeper credential
endpoint. After rotating a Garage key, import it first and then update the
stored Lakekeeper credential:

```bash
make infra-bootstrap-garage
make infra-bootstrap-lakekeeper LAKEKEEPER_BOOTSTRAP_ARGS=--sync-credential
```

The second command updates the stored credential in place. A storage-profile
update also resends the credential; if that update fails after a key rotation,
run `make infra-bootstrap-garage` first (or `make infra-bootstrap`) so Garage
imports the new key, then retry.

If a key ID already exists with a different secret, the Garage bootstrap fails
with two options: replace only that key pair in the env file and rerun, or do a
full local rotation with `make infra-env INFRA_ENV_ARGS=--force &&
make infra-reset && make infra-bootstrap`. The bootstrap imports and verifies
new keys before pruning old same-named keys; Garage cannot re-import a deleted
key ID. Restart consumers after rotation and sync the Lakekeeper credential when
the volume is preserved.

### Garage admin token and RPC secret

`GARAGE_ADMIN_TOKEN` and `GARAGE_RPC_SECRET` are supplied by Compose and are
not persisted. Update the shared env file, then restart Garage; a single-node
deployment has no peer to coordinate.

### Lakekeeper encryption key

`LAKEKEEPER__PG_ENCRYPTION_KEY` encrypts warehouse storage credentials in
`catalog_db.secret`. Lakekeeper has no built-in key rotation or keyring. Check
before changing it:

```sql
SELECT count(*) FROM secret;
```

Zero means changing the key is safe. Non-zero means keep the key stable or
re-supply each warehouse credential through the management API; otherwise the
old ciphertext is unreadable. `--sync-credential` cannot repair a changed
encryption key.

### Postgres role passwords

Change role passwords in place with `ALTER ROLE` (or `\password`) while the
volume stays, then update the env file and recreate the consumers so new pools
use the new password. A full `make infra-env INFRA_ENV_ARGS=--force` also
rotates the Postgres passwords, but Postgres only applies them when initializing
an empty volume; an existing stack needs an in-place `ALTER ROLE` or
`make infra-reset` (which destroys local state).

### Stranded `bootstrap_lifecycle`

The Garage bootstrap creates the ephemeral `bootstrap_lifecycle` key only while
it is changing lifecycle state. It deletes the key in a `finally` block and
sweeps any same-named keys after the layout is ready, before the unknown-key
gate. A cleanup failure reports the stranded key IDs, never the secret.

Recovery:

1. Rerun `make infra-bootstrap-garage`; the bootstrap sweeps the key by name.
2. If it still remains, delete the key by ID through the Garage Admin API and
   rerun the bootstrap.
3. Confirm the final `ListKeys` response contains exactly the three runtime keys
   and no `bootstrap_lifecycle`.

### Full reset

`make infra-reset` is the destructive last resort. Use it only when you accept
losing local Postgres and Garage state (including Lakekeeper state stored in
`catalog_db`), or when rotating the Lakekeeper encryption key without
re-supplying credentials. It is not required for a normal `warehouse_rw`
rotation.

## Runtime vs. admin boundary

| Layer | Modules | Rule |
| --- | --- | --- |
| Runtime | `src/canadian_buildings/lakehouse/settings.py`, `clients.py`, `redaction.py` | Loads only `RUNTIME_ROLES` and runtime settings; never reads admin tokens, superuser passwords, or the Lakekeeper encryption key. |
| Admin | `infra/settings.py`, `infra/env_gen.py`, `infra/bootstrap_garage.py`, `infra/bootstrap_lakekeeper.py`, `infra/docker-compose.yml` | May import `canadian_buildings`; never imported by `src/canadian_buildings/`. |

The one-way import boundary is enforced by
`tests/repo/test_import_boundaries.py`. Downstream phases consume the runtime
factories (`get_s3_client`, `get_iceberg_catalog`, `get_duckdb_connection`)
instead of hand-rolling S3, Iceberg, or DuckDB configuration.

## Garage-to-SeaweedFS portability contract

The local stack is Garage, but the storage boundary is deliberately portable:

- **Hostname:** `127.0.0.1 s3.local` in `/etc/hosts` and the Compose network
  alias `s3.local`. Use the vendor-neutral name to avoid container-versus-host
  split-brain.
- **Buckets:** the canonical names `landing`, `warehouse`, and `serving` are
  fixed. Iceberg manifests reference `s3://warehouse/...`, so a migration does
  not need a key rewrite.
- **Path style:** `path_style = True` and `s3.path-style-access = true` across
  Lakekeeper, DuckDB, PyIceberg, and LanceDB. PyIceberg also sets
  `s3.force-virtual-addressing = false`.
- **Region:** a non-AWS region, `garage`, with `s3.resolve-region = false`.
  AWS-shaped region names trigger partition detection in DuckDB and Lakekeeper.
- **Credentials:** `sts-enabled: false` and `remote-signing-enabled: false`;
  there is no AWS STS credential vending. Clients use static credentials.
- **Versioning:** do not enable S3 bucket versioning. Rely on Iceberg snapshot
  versioning and positional deletes.
- **Keys:** three non-owner runtime keys, `landing_rw`, `warehouse_rw`, and
  `serving_rw`, plus the ephemeral owner key `bootstrap_lifecycle` that exists
  only while lifecycle state is being changed.
- **Lifecycle:** `landing` has a 30-day expiration rule; `warehouse` and
  `serving` have none.
- **Access:** all host ports stay on `127.0.0.1`, and Lakekeeper keeps local
  `allowall` auth until a real authorization backend replaces it.

### `rclone` exit path

SeaweedFS is not implemented. The documented exit path is:

1. Stop all writers to `landing`, `warehouse`, and `serving`.
2. Replace `infra/bootstrap_garage.py` with SeaweedFS-native provisioning for
   the same three buckets, the same three scoped runtime keys, and the same
   30-day `landing` TTL. Do not run `make infra-bootstrap` or
   `make infra-bootstrap-garage` against SeaweedFS; that bootstrap targets
   Garage's Admin API on `:3903`.
3. Copy the three buckets with `rclone`, preserving object keys, for example
   after configuring `garage:` and `seaweedfs:` remotes:
   `rclone copy garage:landing seaweedfs:landing`, and the same for
   `warehouse` and `serving`.
4. Update `LAKEHOUSE_S3_ENDPOINT`, `LAKEHOUSE_S3_REGION`, and the three scoped
   key pairs in the env file.
5. Run only `make infra-bootstrap-lakekeeper` to reconcile the catalog against
   the new endpoint. Add `LAKEKEEPER_BOOTSTRAP_ARGS=--sync-credential` when the
   runtime credentials changed.
6. Verify with `make verify-infra`.

## Two-tier verification

| Tier | Location | Command | Contract |
| --- | --- | --- | --- |
| Offline | `tests/infra/` | `make verify` inside `sbx` | Unit and contract tests for settings, env generation, Compose profiles, bootstraps, clients, redaction, and the Makefile/workflow contract. Pytest excludes `-m infra`. |
| Live | `tests/infra/live/` | `make verify-infra` on the host | Profile-scoped `@pytest.mark.infra` tests for scoped S3 keys, bucket lifecycle, Postgres 18 role isolation, the PyIceberg write to DuckDB read round trip, and Redpanda topic metadata plus probe produce/consume. |

`tests/infra/live/conftest.py` fails closed only when a selected test belongs
to the storage profile: `s3.local` must resolve to loopback. Streaming-only
runs do not require the `/etc/hosts` entry. The live suite loads the shared env
file through `CANADIAN_BUILDINGS_ENV_FILE` and ignores ambient exports.
`.github/workflows/infra-ci.yml` runs the same host sequence on a path-filtered
PR or `main` push: `make host-venv`, `/etc/hosts`, `make infra-env`,
`make infra-up`, `make infra-bootstrap`, `make verify-infra`, then failure-log
upload and teardown. Because this runbook lives under `infra/`, an edit here
triggers that workflow.

## Security checklist

Before any shared or production deployment:

- [ ] Replace Lakekeeper's `allowall` authorization with OIDC plus OpenFGA or
  Cedar.
- [ ] Do not put a reverse proxy in front of Lakekeeper while `allowall` is
  active.
- [ ] Keep Garage S3 (`3900`), Garage admin (`3903`), Postgres (`5432`),
  Lakekeeper (`8181`), and Redpanda (`19092`) on `127.0.0.1`.
- [ ] Keep secrets in the shared env file; never commit a repo-local `.env`.
- [ ] Confirm the warehouse profile keeps `sts-enabled` and
  `remote-signing-enabled` false and has no `key-prefix`.
- [ ] Rotate Postgres passwords and Garage tokens in place; keep the Lakekeeper
  encryption key stable once warehouse credentials exist.
- [ ] Confirm no `bootstrap_lifecycle` key remains after a bootstrap run; the
  key is ephemeral and exists only while lifecycle state is being changed.
- [ ] Before non-local use, terminate TLS, use a secrets manager, and audit
  Lakekeeper warehouse and S3 credentials.

## References

- [Makefile](../Makefile)
- [Target architecture](../docs/architecture.md)
- [Roadmap](../docs/roadmap.md)
- [Runtime settings](../src/canadian_buildings/lakehouse/settings.py)
- [Streaming settings](../src/canadian_buildings/streaming/settings.py)
- [Live infrastructure tests](../tests/infra/live)
- [Infra CI workflow](../.github/workflows/infra-ci.yml)
- [Repository README](../README.md)

---
doc_authority: fact
---

# Local Infrastructure

This directory defines the local-only storage and catalog stack. It is not a
production deployment template.

## Services

| Service | Host port | Notes |
| --- | --- | --- |
| Garage S3 | `3900` | Local object store; bootstrap with `make infra-bootstrap-garage`. |
| Garage admin | `3903` | Requires `GARAGE_ADMIN_TOKEN`; not for general use. |
| Postgres 18 | `5432` | Shared metadata DB with per-service owner roles. |
| Lakekeeper | `8181` | Iceberg REST catalog; local `allowall` auth; bootstrap with `make infra-bootstrap-lakekeeper`. |
| Lakekeeper migrate | none | One-shot; exits after migrations. |

All host ports are bound to `127.0.0.1`. The `s3.local` name is a Compose
network alias; add `127.0.0.1 s3.local` to `/etc/hosts` for host-side S3 access.
The Garage bootstrap uses the loopback endpoint, while the Lakekeeper bootstrap
only sends `http://s3.local:3900` as the warehouse profile for Lakekeeper to
resolve inside Compose. Neither bootstrap requires the host `/etc/hosts` entry.

## Prerequisites

- Docker with Compose v2.
- `127.0.0.1 s3.local` in `/etc/hosts` for host-side S3 clients.
- A shared env file. `make infra-env` creates or fills it; it is not a
  repo-local `.env` by default.
- Infra targets are host-only; run them outside the sbx sandbox.

## Cold start

```bash
make infra-env
make infra-up
make infra-bootstrap
```

Expected: Garage, Postgres, and Lakekeeper become healthy; the
`lakekeeper-migrate` container exits 0 after applying migrations; the Garage
bootstrap assigns the single-node layout, creates `landing`, `warehouse`, and
`serving`, imports the three scoped runtime keys, and installs the 30-day
`landing` TTL. The Lakekeeper bootstrap then initializes the server and
registers an active `warehouse` catalog using the static `warehouse_rw` key
with STS and remote signing disabled. Both bootstraps are safe to rerun and
become zero-mutation no-ops once converged.

## Verify

```bash
curl -sf http://127.0.0.1:8181/health
make infra-bootstrap
curl -sf http://127.0.0.1:8181/management/v1/info
curl -sf http://127.0.0.1:8181/management/v1/warehouse
curl -sf "http://127.0.0.1:8181/catalog/v1/config?warehouse=warehouse"
make infra-logs SERVICE=postgres
```

`/management/v1/info` reports `"bootstrapped": true`. The warehouse list
contains an active `warehouse` entry whose `storage-profile` has `flavor:
"s3-compat"`, `endpoint: "http://s3.local:3900"`, `region: "garage"`,
`path-style-access: true`, `sts-enabled: false`, and
`remote-signing-enabled: false`. The catalog config response has no
remote-signing `sign` endpoint; static credentials mean no vended credentials
are returned on table loads.

The bootstrap summaries report whether Garage layout/lifecycle state changed
and how many Lakekeeper mutations occurred. They print no secrets. Use
`make infra-logs SERVICE=garage` or `SERVICE=lakekeeper` for the others.

For a direct Compose command, resolve the same shared env file used by the
Makefile:

```bash
ENV_FILE="${CANADIAN_BUILDINGS_ENV_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/canadian-buildings/.env}"
docker compose --env-file "$ENV_FILE" -f infra/docker-compose.yml ps
```

To inspect Garage directly, load the shared env file in a subshell and use the
Admin API:

```bash
(
  set -a
  . "$ENV_FILE"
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

`make infra-*` targets ignore exported copies of the managed Compose secrets,
so the shared env file is authoritative. Direct `docker compose` commands still
give exported shell values precedence; use the same file explicitly or unset
stale exports first.

## Stop, reset, and rerun

```bash
make infra-down   # stop containers; keep volumes
make infra-reset  # remove volumes and recreate the stack
```

`make infra-reset` is destructive: it removes the Postgres, Garage, and
Lakekeeper named volumes. Use it only when you accept losing local state. These
are host Docker volumes; `make infra-reset` does not touch the sbx sandbox
volume or repository files.

| Command | Rerun behaviour |
| --- | --- |
| `make infra-env` | Merge-only and safe to rerun; existing values are preserved. |
| `make infra-env INFRA_ENV_ARGS=--force` | Rotates all managed secrets; not idempotent. |
| `make infra-up` | Converges to a running stack; volumes are preserved. |
| `make infra-down` | Converges to stopped containers; volumes are preserved. |
| `make infra-reset` | Converges to a fresh stack; **all local volumes are removed**. |
| `make infra-logs` | Read-only log follow. |
| `make infra-bootstrap-garage` | Converges layout, buckets, scoped keys, and lifecycle; safe to rerun and becomes a zero-mutation no-op. |
| `make infra-bootstrap-lakekeeper` | Bootstraps Lakekeeper and reconciles the `warehouse` catalog; safe to rerun and becomes a zero-mutation no-op. |
| `make infra-bootstrap` | Runs the Garage and Lakekeeper bootstraps in order; does not start Compose. |

## Secret rotation

`make infra-env INFRA_ENV_ARGS=--force` rotates every managed key. After a
warehouse credential exists, keep the Lakekeeper encryption key stable or
re-supply the credential; S3 runtime keys can be rotated in place as described
below.

- Postgres role passwords can be changed in place with `ALTER ROLE` (or
  `\password`) while the volume stays. Update the env file and recreate the
  consumers so new pools use the new password.
- `GARAGE_ADMIN_TOKEN` and `GARAGE_RPC_SECRET` are not persisted. Update the env
  file and restart Garage; a single-node deployment has no peer to coordinate.
- `LAKEKEEPER__PG_ENCRYPTION_KEY` encrypts warehouse storage credentials in
  `catalog_db.secret`. Lakekeeper has no built-in key rotation or keyring.
  Check before changing it:
  ```sql
  SELECT count(*) FROM secret;
  ```
  Zero means changing the key is safe. Non-zero means keep the key stable or
  re-supply each warehouse credential through the management API; otherwise the
  old ciphertext is unreadable. `--sync-credential` cannot repair a changed
  encryption key.
- `warehouse_rw` is stored encrypted in `catalog_db.secret`. Normal
  `make infra-bootstrap` reruns never call the credential endpoint. After
  rotating the Garage key, import it first:
  ```bash
  make infra-bootstrap-garage
  make infra-bootstrap-lakekeeper LAKEKEEPER_BOOTSTRAP_ARGS=--sync-credential
  ```
  The second command updates the stored Lakekeeper credential in place. A
  storage-profile update also resends the credential; if that update fails
  after a key rotation, run `make infra-bootstrap-garage` first (or
  `make infra-bootstrap`) so Garage imports the new key, then retry.
- S3 runtime keys rotate through `make infra-bootstrap-garage`. If a key ID
  exists with a different secret, the bootstrap fails with two options:
  replace only that key pair in the env file and rerun, or do a full local
  rotation with `make infra-env INFRA_ENV_ARGS=--force && make infra-reset &&
  make infra-bootstrap`. The bootstrap imports and
  verifies new keys before pruning old same-named keys; Garage cannot re-import
  a deleted key ID. Restart consumers after rotation and sync the Lakekeeper
  warehouse credential when the volume is preserved.
- `make infra-env INFRA_ENV_ARGS=--force` rotates every managed secret,
  including the Postgres role passwords. Postgres only applies those passwords
  when initializing an empty volume, so an existing stack needs
  `make infra-reset` (destroys local state) or an in-place `ALTER ROLE`.

`make infra-reset` is only required for a full reset, or when rotating the
Lakekeeper encryption key without re-supplying credentials. It is not required
for a normal `warehouse_rw` rotation.

## Current boundaries

- #74 — consumer that relies on Postgres database isolation.
- #75 — broader documentation, including SeaweedFS portability notes.

## Local-only security checklist

Before any shared or production deployment:

- [ ] Replace Lakekeeper's `allowall` authorization with OIDC plus OpenFGA or
  Cedar.
- [ ] Do not put a reverse proxy in front of Lakekeeper while `allowall` is
  active.
- [ ] Keep Garage S3 (`3900`), Garage admin (`3903`), Postgres (`5432`), and
  Lakekeeper (`8181`) on `127.0.0.1`.
- [ ] Keep secrets in the shared env file; never commit a repo-local `.env`.
- [ ] Confirm the warehouse profile keeps `sts-enabled` and
  `remote-signing-enabled` false and has no `key-prefix`.
- [ ] Rotate Postgres passwords and Garage tokens in place; keep the Lakekeeper
  encryption key stable once warehouse credentials exist.
- [ ] Confirm no `bootstrap_lifecycle` key remains after a bootstrap run; the
  key is ephemeral and exists only while lifecycle state is being changed.
- [ ] Before non-local use, terminate TLS, use a secrets manager, and audit
  Lakekeeper warehouse and S3 credentials.

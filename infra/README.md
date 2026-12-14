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
| Lakekeeper | `8181` | Iceberg REST catalog; local `allowall` auth. |
| Lakekeeper migrate | none | One-shot; exits after migrations. |

All host ports are bound to `127.0.0.1`. The `s3.local` name is a Compose
network alias; add `127.0.0.1 s3.local` to `/etc/hosts` for host-side S3 access.
The bootstrap itself uses the loopback endpoint, so it does not require that
entry.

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
make infra-bootstrap-garage
```

Expected: Garage, Postgres, and Lakekeeper become healthy; the
`lakekeeper-migrate` container exits 0 after applying migrations; the bootstrap
assigns the single-node layout, creates `landing`, `warehouse`, and `serving`,
imports the three scoped runtime keys, and installs the 30-day `landing` TTL.
The bootstrap is safe to rerun and becomes a no-op once converged.

## Verify

```bash
curl -sf http://127.0.0.1:8181/health
make infra-bootstrap-garage
make infra-logs SERVICE=postgres
```

The bootstrap summary reports whether the layout was applied and whether the
lifecycle state changed. It prints no secrets. Use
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

## Secret rotation

`make infra-env INFRA_ENV_ARGS=--force` rotates every managed key. That is safe
before a Lakekeeper warehouse credential exists, but it is not a general
in-place rotation after #73.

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
  old ciphertext is unreadable.
- S3 runtime keys rotate through `make infra-bootstrap-garage`. If a key ID
  exists with a different secret, the bootstrap fails with two options:
  replace only that key pair in the env file and rerun, or do a full local
  rotation with `make infra-env INFRA_ENV_ARGS=--force && make infra-reset &&
  make infra-bootstrap-garage`. The bootstrap imports and
  verifies new keys before pruning old same-named keys; Garage cannot re-import
  a deleted key ID. Restart consumers after rotation.
- `make infra-env INFRA_ENV_ARGS=--force` rotates every managed secret,
  including the Postgres role passwords. Postgres only applies those passwords
  when initializing an empty volume, so an existing stack needs
  `make infra-reset` (destroys local state) or an in-place `ALTER ROLE`.

`make infra-reset` is only required for a full reset, or when rotating the
Lakekeeper encryption key without re-supplying credentials.

## Current boundaries

- #73 — Lakekeeper bootstrap and `warehouse` registration.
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
- [ ] Rotate Postgres passwords and Garage tokens in place; keep the Lakekeeper
  encryption key stable once warehouse credentials exist.
- [ ] Confirm no `bootstrap_lifecycle` key remains after a bootstrap run; the
  key is ephemeral and exists only while lifecycle state is being changed.
- [ ] Before non-local use, terminate TLS, use a secrets manager, and audit
  Lakekeeper warehouse and S3 credentials.

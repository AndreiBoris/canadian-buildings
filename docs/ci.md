---
doc_authority: fact
---

# Continuous Integration

The `Quality Gate` workflow (`.github/workflows/quality-gate.yml`) runs the same
checks as the local pre-commit gate on every pull request and every push to
`main`.

## Triggers and permissions

| Event | Behaviour |
| --- | --- |
| `pull_request` | Runs on every PR update. Superseded PR runs are cancelled. |
| `push` to `main` | Runs after merge. A main-branch run is never cancelled by a newer push. |

The job uses `contents: read` and no repository secrets. Actions are pinned by
full commit SHA with the release tag in a comment; bump both together. The
pinned actions run on Node 24.

## What runs

| Step | Command | Purpose |
| --- | --- | --- |
| Secrets | `make secrets` | `betterleaks` scan of the working tree |
| Lint | `make lint` | ruff, yamllint, yamlfmt, check-jsonschema, taplo, actionlint, hadolint, shellcheck |
| Type check | `make typecheck` | pyrefly against the locked `/opt/venv` |
| Tests | `make test` | pytest from `/opt/venv` |

All four gate steps run even if an earlier gate fails, so one CI run reports
every failure instead of hiding later problems behind a fail-fast step.

The first step stages the sandbox kit with
`development/sandbox/opencode-strict/apply-rules.sh` into `$RUNNER_TEMP/sbx-kit`,
then builds `opencode.dockerfile` from that directory.

## Why CI builds the sandbox image

The Dockerfile `ARG`s and `uv.lock` are the single source of truth for tool and
dependency versions. CI builds the same image the sandbox uses instead of
re-installing a second copy of the toolchain on the runner, so the versions
cannot drift.

- The image is built, not pushed. Publishing is out of scope.
- Buildx uses the GitHub Actions layer cache (`type=gha`, `mode=min`).
- `ignore-error=true` keeps a read-only cache export on fork PRs from failing
  the build.
- A cold build is the expensive path; warm runs should reuse the toolchain
  layers. If warm runs are still slow, the follow-up is a slim `toolchain` stage
  in the Dockerfile, not a duplicate install script in CI.

## Offline gate

The gate containers run with `--network none` and `USE_FIXTURES=true`. The gate
is expected to pass without external calls; an accidental network dependency
fails CI instead of passing silently. The image build itself still needs network
to pull base images and packages.

## Failure output

Each target is teed to `$RUNNER_TEMP/quality-gate/<target>.log` under
`set -o pipefail`, so a failing `make` is not masked by `tee`.

- On failure, the four logs are uploaded as the `quality-gate-logs` artifact
  (7-day retention, `if-no-files-found: ignore`).
- The job summary shows a step-outcome table and the last 40 lines of each
  failed gate log.
- A job-level `::error` annotation points at the summary and artifact.
- `RUFF_OUTPUT_FORMAT=github` gives ruff findings line-accurate annotations.
- Secret-scan output is redacted (`--redact`) and the summary never echoes the
  secrets log.

## Reproduce locally

The normal local path is the sandbox-aware gate:

```bash
make verify
```

`make verify` runs the stale-image guard, `make secrets`, `make lint`,
`make typecheck`, and `make test` inside the sandbox. CI runs the same targets
inside the image; the stale-image guard is effectively satisfied because the
image is built from the checked-out commit.

To reproduce the CI container path on a host with Docker:

```bash
KIT_TARGET_DIR=/tmp/sbx-kit development/sandbox/opencode-strict/apply-rules.sh
docker build -t canadian-buildings-quality-gate:local \
  -f /tmp/sbx-kit/opencode.dockerfile /tmp/sbx-kit
docker run --rm --network none --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e XDG_CACHE_HOME=/tmp/.cache \
  -e XDG_CONFIG_HOME=/tmp/.config \
  -e CI=true -e GITHUB_ACTIONS=true -e USE_FIXTURES=true \
  -e RUFF_OUTPUT_FORMAT=github \
  -v "$PWD:/workspace" -w /workspace \
  --entrypoint bash canadian-buildings-quality-gate:local \
  -c 'exec make --no-print-directory verify'
```

## Tool versions

Versions live only in `development/sandbox/opencode-strict/opencode.dockerfile`.
The workflow includes a toolchain-version step that prints ruff, pyrefly,
yamllint, check-jsonschema, taplo, yamlfmt, actionlint, hadolint, shellcheck,
betterleaks, Python, and pytest versions to the job log for comparison with
`make sbx-accept`.

## Secret scanning scope

`make secrets` runs `betterleaks dir --redact --no-banner .`, which scans the
working tree of the checked-out commit. It does not scan commit history. A
secret added and removed within the same PR is not detected by the tree scan.

History and commit-range scanning belong to #20. This ticket covers the required
per-PR working-tree scan only.

## Required check

After the first green run, a maintainer should add `quality-gate` as a required
status check in the repository ruleset. The workflow cannot enforce itself until
that is set.

Pull requests from forks run untrusted code (including the Dockerfile build) on
an ephemeral runner with no secrets and a read-only token.

## Out of scope

- Deployment, release automation, or publishing the toolchain image.
- A multi-version Python matrix; the sandbox has one fixed interpreter.
- The sandbox runtime's negative network checks; those belong to the sandbox
  acceptance path, not CI.

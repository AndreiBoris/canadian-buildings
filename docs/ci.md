---
doc_authority: fact
---

# Continuous Integration

The `Quality Gate` workflow (`.github/workflows/quality-gate.yml`) runs the same
checks as the local pre-commit gate on every pull request and every push to
`main`. A separate `Secrets` workflow scans commit history on the same events;
see [Secrets history workflow](#secrets-history-workflow). Path-filtered
`Producer CI` and `Infra CI` workflows run narrower checks; see below.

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

`make lint` also checks the `contracts/*.schema.json` files against their
metaschema and validates `ingestion/config/http_defaults.yaml`,
`federal_sources.yaml`, and `cities.yaml` against their schemas. The
contract, `property_transactions.schema.json`, is validated against the producer
output by the contract tests in `make test`.

All four gate steps run even if an earlier gate fails, so one CI run reports
every failure instead of hiding later problems behind a fail-fast step.

After checkout, the workflow stages the sandbox kit with
`development/sandbox/opencode-strict/apply-rules.sh` into `$RUNNER_TEMP/sbx-kit`,
then builds `opencode.dockerfile` from that directory.

## Secrets history workflow

`.github/workflows/secrets.yml` is the server-side backstop for secrets that
bypass the local hook. It runs on every pull request and every push to `main`.

| Event | Range | Behaviour |
| --- | --- | --- |
| `pull_request` | `base.sha..head.sha` | Scans the PR commits. A superseded PR run is cancelled. |
| `push` to `main` | `HEAD` | Scans all history reachable from the pushed commit. |

The checkout uses `fetch-depth: 0` so both base and head remain available. The
workflow verifies the selected SHAs with `git cat-file` and fails when the
selected range is empty. Do not use `--log-opts="..HEAD"`: `..HEAD` means `HEAD..HEAD`
and scans zero commits.

The scan runs the pinned `ghcr.io/betterleaks/betterleaks:v1.9.0` image by
digest as the runner UID/GID, with `--network none`, full `--redact` (never a
percentage), `--verbose`, `--report-format sarif`, and
`--report-path /out/betterleaks.sarif`. The checkout is mounted read-only; the
SARIF and log are written under `$RUNNER_TEMP/betterleaks`. The job uses
`actions: read`, `contents: read`, and `security-events: write`.

### Config policy and trusted extraction

The only allowed scanner config is the reviewed root `.betterleaks.toml`. The
guard rejects `.gitleaks.toml`, `.betterleaksignore`, `.gitleaksignore`, and a
symlinked `.betterleaks.toml`. An explicit `--config` does not disable
ignore-file discovery, so those files must stay blocked.

The history scan never uses a pull request's own config:

| Event | Config source | Missing config |
| --- | --- | --- |
| `pull_request` | `git show <base.sha>:.betterleaks.toml` | Omit `--config` and use betterleaks' embedded defaults (bootstrap only). |
| `push` to `main` | `git show HEAD:.betterleaks.toml` | Fail the job. |

The extracted config must be mode `100644` or `100755`. The workflow validates
the workspace config and the extracted trusted config inside the pinned
betterleaks container with `--network none` and read-only mounts, and fails if
either resolves to zero rules or drops `[extend] useDefault = true`.

The two checks use different configs by design:

- `quality-gate` runs `make secrets`, which scans the pull request's working
  tree with the **pull request's** config.
- `Secrets` scans the commit range with the **base** config.

A single pull request that adds both an allowlist and a fixture can therefore
pass `quality-gate` and fail `Secrets`. A new path allowlist must merge first;
add the fixture in a second pull request. A one-off inline
`# betterleaks:allow` can ship with the fixture because it lives in the file
content and the history scan honors it.

Inline `# betterleaks:allow` is the preferred one-off suppression. The workflow
does not pass `--ignore-gitleaks-allow`. Base-SHA extraction is defense in
depth: a same-repository pull request can edit the workflow itself, so review,
branch protection, and a recommended `CODEOWNERS` rule for `.betterleaks.toml`
and `.github/workflows/` remain the enforcement layer. Full policy:
[`development/secrets.md`](development/secrets.md).

### SARIF and code scanning

SARIF upload is enabled by default for public repositories. For private or
internal repositories, set the repository variable
`ENABLE_CODE_SCANNING=true` after enabling GitHub Code Security / Advanced
Security. Leave it unset to keep the SARIF artifact only. Set it to `false` to
disable SARIF upload entirely.

Fork pull requests skip SARIF upload because the token is read-only; the
`betterleaks-report` artifact is still uploaded. Upload failures are
non-fatal (`continue-on-error`) and never mask a failed secret scan. The
artifact contains `betterleaks.sarif` and the redacted `betterleaks.log` and is
retained for 7 days. The report is uploaded only when the scan actually ran; a
cancelled run or an early guard failure does not try to upload missing files.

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

## Producer CI (advisory)

`.github/workflows/producer-ci.yml` runs `make test-producer` only when
`producer/**` or the workflow itself changes. It is **advisory**: the required
`quality-gate` and `secrets` checks remain the enforcement point, so unrelated
PRs never wait on a path-filtered required check.

- The synthetic boundary is enforced on every PR by
  `tests/repo/test_import_boundaries.py`, which runs inside `quality-gate`
  through `make test`.
- Producer CI reuses the baked image via
  `.github/actions/build-sandbox-image` with an **empty** cache scope, so it
  shares the unscoped `quality-gate` layer cache instead of maintaining a
  duplicate cold cache.
- `test-producer` is deliberately excluded from `make verify` so producer unit
  tests stay isolated from the global gate.
- `make verify` validates the producer CLI stdout and backfill Parquet output
  against the committed `contracts/property_transactions.schema.json` as
  black-box subprocess checks.

## Infra CI

`.github/workflows/infra-ci.yml` runs the live infrastructure tier on
path-filtered pull requests and `main` pushes: `infra/**`,
`src/canadian_buildings/lakehouse/**`, `src/canadian_buildings/streaming/**`,
`src/canadian_buildings/env_file.py`, `ingestion/config/**`, `tests/infra/**`,
`pyproject.toml`, `uv.lock`, `Makefile`, and the workflow itself. It creates the
host `.venv` with `make host-venv`, maps `s3.local` to loopback in `/etc/hosts`,
points `CANADIAN_BUILDINGS_ENV_FILE` at a runner-temp file, then runs
`make infra-env`, `make infra-up`, `make infra-bootstrap`, and
`make verify-infra`. The default `INFRA_PROFILES` is `storage streaming`, so the
run also starts and bootstraps Redpanda. On failure it uploads the
`infra-ci-logs` artifact; teardown runs `make infra-down` on every outcome. The
job uses `contents: read` and no repository secrets.

## Offline gate

The gate containers run with `--network none` and `USE_FIXTURES=true`. The gate
is expected to pass without external calls; an accidental network dependency
fails CI instead of passing silently. The `Secrets` history scan also runs with
`--network none`. The image build itself still needs network to pull base
images and packages.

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

The `Secrets` workflow uploads `betterleaks-report` when the scan runs, whether
it passes or fails. The artifact contains the SARIF report and the redacted
verbose log; a cancelled run or an early guard failure does not upload it.

## Reproduce locally

The normal local path is the sandbox-aware gate:

```bash
make verify
```

`make verify` runs the stale-image guard, `make secrets`, `make lint`,
`make typecheck`, and `make test` inside the sandbox. CI runs the same targets
inside the image; the stale-image guard is effectively satisfied because the
image is built from the checked-out commit.

`make pre-pr` runs the pre-PR preflight in `development/pre-pr-verify.sh` for
the current topic branch. It checks repository state, branch name and hooks, the
base comparison, diff scope, and artifact hygiene, then runs the gates CI would
run for the changed paths: `make verify` always, `make test-producer` when
`producer/**` changes, and `make verify-infra` when an `infra-ci.yml` path
filter matches. It is a local convenience, not a CI workflow. Run it from the
host; it delegates `make verify` into the sandbox and keeps `make verify-infra`
host-only. Pass options through `PRE_PR_ARGS`, for example
`PRE_PR_ARGS="--dry-run"` or
`PRE_PR_ARGS="--yes"`. Exit status `0` means every required check and gate
passed, `1` means a check or gate failed, and `2` means a required gate was
skipped or could not run.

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

The history scan can be reproduced locally with the same betterleaks flags:

```bash
# PR range
betterleaks git --log-opts="$(git merge-base origin/main HEAD)..HEAD" \
  --config .betterleaks.toml \
  --redact --verbose --report-format sarif \
  --report-path /tmp/betterleaks.sarif .

# Main history
betterleaks git --log-opts=HEAD \
  --config .betterleaks.toml \
  --redact --verbose --report-format sarif \
  --report-path /tmp/betterleaks.sarif .
```

## Tool versions

Gate tool versions live in
`development/sandbox/opencode-strict/opencode.dockerfile`. The `Secrets`
workflow pins its own betterleaks image by digest; bump the Dockerfile version
and the workflow version/digest together. The quality-gate workflow includes a
toolchain-version step that prints ruff, pyrefly, yamllint, check-jsonschema,
taplo, yamlfmt, actionlint, hadolint, shellcheck, betterleaks, Python, and
pytest versions to the job log for comparison with `make sbx-accept`.

## Secret scanning scope

`make secrets` runs
`betterleaks dir --config .betterleaks.toml --redact --verbose --no-banner .`,
which scans the working tree of the checked-out commit, including untracked and
gitignored files. It is the local-parity check in `quality-gate`.

The `Secrets` workflow scans commit history: the PR range `base.sha..head.sha`
and all `main` history with `HEAD`. This catches a secret added and later
removed within a PR, which the working-tree scan cannot see.

Keeping both is intentional. The tree scan catches content that survives in the
checked-out tree, while the history scan catches commits that no longer appear
in the final tree. A secret introduced only during a merge-conflict resolution is
not shown by plain `git log -p`; the tree scan covers it while it remains, and
this merge-conflict gap is a known limitation.

Config, allowlists, baselines, and the finding playbook are defined in
[`development/secrets.md`](development/secrets.md). The local pre-commit hook
also runs `make secrets-staged` against the index; it is not part of
`make verify` or CI.

## Required check

The `quality-gate` and `secrets` checks should both be required on `main`. The
`secrets` check is the history backstop; `quality-gate` keeps the working-tree
scan and the rest of the gate. The workflow is `Secrets` and the job name is
`secrets`; the PR template names that check. After the first green `secrets`
run, a maintainer adds it to the repository ruleset. The workflow cannot
enforce itself until that is set.

Pull requests from forks run untrusted code (including the Dockerfile build) on
an ephemeral runner with no secrets and a read-only token.

## Out of scope

- Deployment, release automation, or publishing the toolchain image.
- A multi-version Python matrix; the sandbox has one fixed interpreter.
- The sandbox runtime's negative network checks; those belong to the sandbox
  acceptance path, not CI.
- Disabling default betterleaks rules or adding a repo-wide allowlist.
- Running the local pre-commit staged scan in CI; it is a hook-only check.
- Upgrading betterleaks to v1.10+/v2; the scan and reporting contract changes.

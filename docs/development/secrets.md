---
doc_authority: intent
---

# Secret Scanning

`betterleaks` is the secret scanner. This document defines its configuration,
the scan modes, the false-positive and baseline policy, and the response to a
finding. The commands here are the contract; the `Makefile` and CI run the same
flags.

## Configuration

The repository has one reviewed scanner config, `.betterleaks.toml`:

```toml
betterleaksMinVersion = "v1.9.0"

[extend]
useDefault = true
```

- `[extend] useDefault = true` is required. A config without it resolves to
  **zero rules** and a scan passes without checking anything.
- `betterleaksMinVersion` declares the minimum scanner version. In
  `betterleaks` 1.9.0 it is advisory: a lower scanner only logs a warning.
  The real version guard is the pinned Dockerfile image and the pinned
  `Secrets` workflow image/digest. Bump them together.
- Every scan passes `--config .betterleaks.toml` explicitly. Do not rely on
  auto-discovery.
- The config is default-only. Do not disable default rules.

Validate the config with:

```bash
betterleaks config check .betterleaks.toml
```

`make secrets-config` runs that command and also fails if the resolved config
has zero rules or is missing `useDefault = true`. `make lint` and
`make verify` run the same check.

### CI config trust and the two-PR rule

The `Secrets` history workflow never scans a pull request with that pull
request's own config:

- `pull_request`: extract `.betterleaks.toml` from `base.sha`.
- `push` to `main`: extract `.betterleaks.toml` from `HEAD`; a missing config
  fails the job.
- Bootstrap only: if a pull request's base predates `.betterleaks.toml`, the
  history scan omits `--config` and uses betterleaks' embedded defaults. That
  is functionally identical to the checked-in default-only config and never
  reads the pull request's config.

The workflow also validates both the workspace config and the extracted
trusted config inside the pinned betterleaks container with `--network none`
and read-only mounts. It fails if either config has zero rules or drops
`useDefault = true`.

Because the history scan uses the **base** config, a new path allowlist must
merge before the fixture that needs it:

1. **PR 1:** add the narrow `[[allowlists]]` entry to `.betterleaks.toml`.
   There is no fixture yet, so the scan passes.
2. **PR 2:** add the synthetic fixture under `tests/fixtures/`. The base
   config now allows that path.

A one-off inline `# betterleaks:allow` can ship in the same pull request as the
fixture because it lives in the file content and is honored by the history
scan. Use the two-PR sequence only for a recurring fixture path.

The quality gate (`make secrets`) scans the pull request's working tree with
the pull request's config, so a single-PR allowlist-plus-fixture can pass
`quality-gate` while failing the `Secrets` history scan. That is expected: the
history scan is the enforcement point, and it uses the base config.

Base-SHA extraction is defense-in-depth. A same-repository pull request can
edit `.github/workflows/secrets.yml` itself. Human review, branch protection,
and (recommended) a `CODEOWNERS` rule for `.betterleaks.toml` and
`.github/workflows/` remain the enforcement layer.

### Upgrading betterleaks

Upgrading to v1.10+/v2 is a separate ticket. Those versions reportedly change
the config, baseline, validation, and allowlist contract; verify the new
semantics before changing the pins. When upgrading:

1. Bump `BETTERLEAKS_VERSION` in
   `development/sandbox/opencode-strict/opencode.dockerfile`.
2. Bump `BETTERLEAKS_VERSION` and `BETTERLEAKS_DIGEST` in
   `.github/workflows/secrets.yml` together.
3. Raise `betterleaksMinVersion` only if the new minimum is required.
4. Run `make secrets-config`, `make secrets`, and the history scan.
5. Fix any new findings. A pre-existing, non-live history finding may use a
   baseline with repository-owner approval; never add a broad allowlist.

## Scan modes

| Mode | Command | Scope | Catches | Does not catch |
| --- | --- | --- | --- | --- |
| Working tree | `betterleaks dir …` | Every file under `.`, including untracked and gitignored files; excludes `.git` | Secrets in the current checkout, including files not staged or committed | Index-only content when the working tree differs; history |
| Index | `betterleaks git --pre-commit --staged …` | The exact staged payload | A secret that exists only in the index | Untracked or unstaged content; history |
| History | `betterleaks git …` | All commits reachable from the target | Committed secrets, even if later deleted from the tree | Uncommitted content; other branches |
| CI range | `betterleaks git --log-opts="<base>..<head>" …` | The pull request commits | A secret added and removed within the pull request | Commits already on the base branch (covered by the `main` scan) |

The local commands:

```bash
# Working tree (make secrets)
betterleaks dir --config .betterleaks.toml --redact --verbose --no-banner .

# Exact index payload (make secrets-staged)
betterleaks git --pre-commit --staged --config .betterleaks.toml \
  --redact --verbose --no-banner .

# Full reachable history
betterleaks git --config .betterleaks.toml --redact --verbose --no-banner .
```

The CI history scan uses the same flags plus SARIF output:

```bash
betterleaks git --log-opts="<base>..<head>" \
  --config /out/.betterleaks.toml \
  --redact --verbose \
  --report-format sarif \
  --report-path /out/betterleaks.sarif .
```

`/out` is the container mount for `$RUNNER_TEMP/betterleaks` on the runner.
When the base commit predates the config, the workflow omits `--config` and
uses embedded defaults, as described above.

`dir` scans untracked **and gitignored** files. A local `.env` with a real
secret therefore fails `make secrets`; that is intentional. Never put a real
secret in a local file inside the worktree.

`make infra-env` follows the same rule. Its default write target is
`$CANADIAN_BUILDINGS_ENV_FILE` if set, otherwise
`${XDG_CONFIG_HOME:-~/.config}/canadian-buildings/.env`; it never selects a
repo-local `.env` implicitly. Writing into a worktree requires an explicit
`make infra-env ENV_FILE=.env` (or `--env-file .env`) and will make
`make secrets` fail until the file is removed or moved.

Infra secret rotation is not all-or-nothing: Postgres role passwords and Garage
tokens can be rotated in place, but `LAKEKEEPER__PG_ENCRYPTION_KEY` must stay
stable once warehouse credentials exist. See
[`infra/README.md`](../../infra/README.md#secret-rotation).

## Validation and redaction

- `--validation` stays off in the sandbox, hooks, and CI. It would send
  candidate secrets to external services and requires network access. Do not
  add it to any repository command.
- Every scan passes `--redact` with no percentage. `--redact=20` only partially
  masks a secret; full masking is required.
- Reports and baselines are written to `$RUNNER_TEMP` or `/tmp`, never inside
  the worktree. `dir` scans the worktree and would scan a report left there.
- Reports are artifacts, not repository content. Never commit an unredacted
  report. Delete any artifact that contains an unredacted value.

## False positives

Prefer the narrowest suppression:

1. **One-off false positive:** append `# betterleaks:allow` to the same line
   as the finding and re-run the scan. In betterleaks 1.9.0 the comment must be
   on the matching line; a comment on the previous line does not suppress it.
   Standardize on `# betterleaks:allow`; do not add `# gitleaks:allow`.
2. **Recurring fixture path:** add one `[[allowlists]]` entry with an anchored
   `paths` regex and a description:

   ```toml
   [[allowlists]]
   description = "Synthetic credential fixtures; never real secrets"
   paths = ['''^tests/fixtures/''']
   ```

Rules:

- Add the allowlist only after a synthetic fixture actually triggers a
  finding. The current config is default-only because no fixture exists and
  the tree and history are clean.
- Allowlist paths, not secret values. Never use `regexes` that match credential
  shapes, and never allowlist `src/`, `docs/`, the repository root, or a
  production path.
- Never add a repo-wide allowlist such as `paths = ['''.*''']`.
- Keep the entry as narrow as possible and explain it in `description`.
- Reviewers must see a synthetic fixture, not a real secret.

If the first fixture triggers a finding, use the two-PR sequence above: merge
the narrow allowlist first, then add the fixture. A one-off inline
`betterleaks:allow` can land with the fixture instead.

## Baselines

`--baseline-path` ignores findings by fingerprint. It is only for
**pre-existing history findings** that cannot reasonably be rewritten:

- Rotate or revoke the credential first. Never baseline a live secret.
- Generate the baseline with the **same scan mode and range** as the failing
  scan. A `dir` baseline does not match a `git` finding.
- Generate it with `--redact` and store it outside the repository, for example:

  ```bash
  betterleaks git --config .betterleaks.toml --redact \
    --report-format json \
    --report-path "${RUNNER_TEMP:-/tmp}/betterleaks-baseline.json" \
    --log-opts="<base>..<head>" .

  betterleaks git --config .betterleaks.toml --redact \
    --baseline-path "${RUNNER_TEMP:-/tmp}/betterleaks-baseline.json" \
    --log-opts="<base>..<head>" .
  ```

`secrets.yml` does not currently wire `--baseline-path`. Adding a CI baseline
is an explicit repository-owner workflow change, not an automatic path.

- The repository owner approves the baseline and the approval is recorded in
  the pull request. Do not commit a baseline.
- A baseline is not a fix and does not cover new findings. If a new finding
  appears, the scan fails.

## Finding playbook

1. **Stop.** Do not push, force-push, or open a pull request with the finding.
   Do not paste the raw value into chat, prompts, tickets, commit messages, or
   pull request comments.
2. **Identify the scope.** Re-run the scan with `--redact` and note the rule,
   path, commit, and whether the finding is in the working tree, the index, or
   history. If output is unredacted, discard it.
3. **Rotate or revoke immediately.** A secret pushed to a remote is
   compromised, even on a draft branch or a branch later force-pushed away;
   GitHub retains unreachable commits and pull request refs. Rotation is
   mandatory and comes before any cleanup.
4. **Remove it from the tree and index.** Replace the value with an environment
   variable or secret manager, remove the file from the index if needed, and
   update `.gitignore` when appropriate. Do not commit the real value again.
5. **Assess history rewrite with the human.** The repository owner decides
   whether rewriting published history is worth the coordination cost. Agents
   prepare the plan but never rewrite published history or force-push.
6. **If rewrite is declined,** a redacted baseline may be approved only after
   the credential is rotated or revoked. Never baseline a live secret.
7. **Verify.** Run `make secrets`, `make secrets-staged`, and the history scan.
   Confirm the finding is gone and no new findings appear. Use redacted
   evidence only.
8. **Record and clean up.** Note the rotation and the decision in the ticket or
   pull request without secret values. Delete CI artifacts that contain the
   value.

### Owners

| Action | Owner |
| --- | --- |
| Rotate or revoke the credential | The credential owner: the maintainer who created or owns the affected secret. If it is a shared CI/repository credential or there is no individual owner, the repository/org owner. |
| Decide and perform a history rewrite | The repository owner, the human who owns the remote (`AGENTS.md` §4.5). Agents prepare only. |
| Approve a baseline | The repository owner. |
| Verify the fix and open the pull request | The author, reviewed by a maintainer. |

## Verification recipes

A synthetic token outside the allowlist must fail in both scan modes and be
redacted. Run this from the repository root:

```bash
token="$(python3 -c 'import secrets; print("ghp_" + secrets.token_hex(18))')"
printf 'token = "%s"\n' "$token" > leak-check.txt

make secrets          # expected: non-zero, token printed as REDACTED
git add leak-check.txt
make secrets-staged   # expected: non-zero, token printed as REDACTED

git reset -- leak-check.txt
rm -f leak-check.txt
git status --short    # expected: clean
```

A fixture inside an allowed path is suppressed only after the allowlist entry
is on the base branch. Add the synthetic fixture under `tests/fixtures/`, run
`make secrets`, and confirm no finding. Then run the history scan with the
base config. If the allowlist is not on the base branch yet, use the two-PR
sequence or a same-line `betterleaks:allow` for the one-off fixture.
